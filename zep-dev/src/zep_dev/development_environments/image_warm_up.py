"""Resolve and pull an Environment's required images before readiness waits."""

import sys
import time
from collections.abc import Iterable, Mapping, Sequence

import yaml

from zep_dev.development_environments import helm, kubernetes
from zep_dev.development_environments.chart_sources import ChartRef
from zep_dev.development_environments.kubernetes import Event, KubernetesObject, Pod
from zep_dev.development_environments.services import HelmService
from zep_dev.development_environments.target import ExecutionTarget
from zep_dev.development_environments.templates import EnvironmentTemplate
from zep_dev.errors import ZepDevError


def _image_refs(documents: Iterable[object]) -> set[str]:
    """Every non-empty string under an `image` key, at any depth."""
    refs: set[str] = set()

    def visit(value: object) -> None:
        if isinstance(value, Mapping):
            image = value.get("image")
            if isinstance(image, str) and image.strip():
                refs.add(image.strip())
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    for document in documents:
        visit(document)
    return refs


def resolve_image_refs(
    target: ExecutionTarget,
    template: EnvironmentTemplate,
    charts: Sequence[ChartRef],
) -> tuple[str, ...]:
    """The images the Environment's charts render, and those its Template names.

    The Template's `services` and `applications` name images that no manifest
    shows: a CNPG image catalog, and images an Application starts at runtime.
    The list may hold an image twice under different spellings; pulling it again
    costs nothing.
    """
    documents: list[object] = [
        template.model_dump(include={"services", "applications"})
    ]
    for ref in charts:
        application = template.applications.get(ref.name)
        values = application.values if application is not None else {}
        documents.extend(
            yaml.safe_load_all(helm.render_application(target, ref, values))
        )
    for name, service in template.services.items():
        if isinstance(service, HelmService):
            documents.extend(
                yaml.safe_load_all(helm.render_service(target, name, service))
            )
    return tuple(sorted(_image_refs(documents)))


_WARM_UP = "zep-dev-warm-up"
_WARM_UP_SELECTOR = f"app.kubernetes.io/name={_WARM_UP}"
_WARM_UP_TIMEOUT_SECONDS = 30 * 60
_WARM_UP_POLL_SECONDS = 5
# Kind's sandbox image, so already on every node; pulled like any other otherwise.
_HOLD_IMAGE = "registry.k8s.io/pause:3.10"
# The kubelet's messages for a failed pull, and for a reference it cannot parse.
# Matched anywhere: similar events are merged under a "(combined from ...)" prefix.
_PULL_FAILURE_MESSAGES = (
    "Failed to pull image",
    "Failed to apply default image tag",
    "Error: InvalidImageName",
)
# Pull failures retrying cannot fix: a malformed reference, a tag or repository
# that does not exist, and Docker Hub's answer for a repository that does not
# exist or cannot be read. Network failures and rate limits are retried.
_PERMANENT_PULL_FAILURES = ("InvalidImageName", "code = NotFound", "pull access denied")


def _warm_up_manifest(
    target: ExecutionTarget, refs: Sequence[str], nodes: Sequence[str]
) -> KubernetesObject:
    """A DaemonSet with a Pod on each node, ready once every ref is pulled there.

    Each ref is an image volume, so the kubelet pulls it with the node's
    credentials and naming, as it will for the workload, without running it.
    The Pods tolerate every taint: a new cluster's nodes are tainted until they
    are ready, and that must not decide which nodes are warmed.
    """
    labels = {"app.kubernetes.io/name": _WARM_UP}
    selected = {
        "key": "kubernetes.io/hostname",
        "operator": "In",
        "values": list(nodes),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": _WARM_UP, "namespace": target.namespace, "labels": labels},
        "spec": {
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "terminationGracePeriodSeconds": 0,
                    "tolerations": [{"operator": "Exists"}],
                    "affinity": {
                        "nodeAffinity": {
                            "requiredDuringSchedulingIgnoredDuringExecution": {
                                "nodeSelectorTerms": [{"matchExpressions": [selected]}]
                            }
                        }
                    },
                    "containers": [
                        {
                            "name": "hold",
                            "image": _HOLD_IMAGE,
                            "volumeMounts": [
                                {
                                    "name": f"image-{index}",
                                    "mountPath": f"/images/{index}",
                                    "readOnly": True,
                                }
                                for index in range(len(refs))
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": f"image-{index}",
                            "image": {"reference": ref, "pullPolicy": "IfNotPresent"},
                        }
                        for index, ref in enumerate(refs)
                    ],
                },
            },
        },
    }


def _pull_failures(
    events: Sequence[Event], pods: Sequence[Pod]
) -> list[tuple[str, Event]]:
    """Each warm-up Pod's failed pulls, with its node.

    Events, not a container's waiting state: with several image volumes, the
    waiting state shows only the last failure, which can hide a permanent one.
    """
    nodes = {pod.metadata.name: pod.spec.nodeName for pod in pods}
    return [
        (nodes[event.involvedObject.name], event)
        for event in events
        if event.involvedObject.name in nodes
        and any(message in event.message for message in _PULL_FAILURE_MESSAGES)
    ]


def _is_permanent_pull_failure(event: Event) -> bool:
    return any(signal in event.message for signal in _PERMANENT_PULL_FAILURES)


def _pull_failure_report(failures: Sequence[tuple[str, Event]]) -> str:
    if not failures:
        return "  no pull failures reported"
    return "\n".join(f"  {node}: {event.message}" for node, event in failures)


def warm_up_images(
    target: ExecutionTarget, refs: Sequence[str], nodes: Sequence[str]
) -> None:
    """Pull every ref onto each of the nodes, before anything waits on them.

    Each call starts a fresh attempt, so nothing left by an earlier attempt is
    read as this one's. The DaemonSet is deleted once every node has a ready Pod;
    on failure it stays, with the Pods and events that say which image failed.
    """
    if not refs:
        return
    print(
        f"Warming {len(refs)} images before provisioning services and applications",
        file=sys.stderr,
        flush=True,
    )
    namespace = f"--namespace={target.namespace}"
    kubernetes.kubectl(
        target,
        "delete",
        f"daemonset/{_WARM_UP}",
        namespace,
        "--ignore-not-found",
        "--cascade=foreground",
        "--wait",
        "--timeout=60s",
    )
    manifest = _warm_up_manifest(target, refs, nodes)
    kubernetes.kubectl(target, "apply", "-f", "-", input=yaml.safe_dump(manifest))
    deadline = time.monotonic() + _WARM_UP_TIMEOUT_SECONDS
    while True:
        pods = kubernetes.observe_pods(target, _WARM_UP_SELECTOR)
        missing = set(nodes) - {pod.spec.nodeName for pod in pods if pod.ready}
        if not missing:
            break
        failures = _pull_failures(kubernetes.observe_warning_events(target), pods)
        if any(_is_permanent_pull_failure(event) for _node, event in failures):
            raise ZepDevError(
                f"Images cannot be pulled:\n{_pull_failure_report(failures)}"
            )
        if time.monotonic() >= deadline:
            raise ZepDevError(
                f"Images not pulled within {_WARM_UP_TIMEOUT_SECONDS // 60} minutes "
                f"on {', '.join(sorted(missing))}:\n{_pull_failure_report(failures)}"
            )
        time.sleep(_WARM_UP_POLL_SECONDS)
    kubernetes.kubectl(target, "delete", f"daemonset/{_WARM_UP}", namespace)
