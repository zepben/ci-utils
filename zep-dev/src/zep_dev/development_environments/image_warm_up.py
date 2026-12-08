"""Resolve and pull an Environment's required images before readiness waits."""

import logging
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import TextIO

import yaml

from zep_dev.development_environments import helm, kind, kubernetes
from zep_dev.development_environments.chart_sources import ChartRef
from zep_dev.development_environments.kubernetes import Event, KubernetesObject, Pod
from zep_dev.development_environments.services import CnpgService, HelmService
from zep_dev.development_environments.target import ExecutionTarget
from zep_dev.development_environments.templates import EnvironmentTemplate
from zep_dev.errors import ZepDevError

LOG = logging.getLogger(__name__)


def _field(value: object, *path: str) -> object:
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _pod_specs(resource: object) -> Iterator[Mapping[str, object]]:
    """PodSpec locations in Kubernetes workload manifests, not arbitrary YAML."""
    if not isinstance(resource, dict):
        return
    kind = resource.get("kind")
    if not isinstance(kind, str):
        return
    if kind == "List":
        items = resource.get("items")
        if isinstance(items, list):
            for item in items:
                yield from _pod_specs(item)
        return
    path = {
        "Pod": ("spec",),
        "PodTemplate": ("template", "spec"),
        "CronJob": ("spec", "jobTemplate", "spec", "template", "spec"),
    }.get(kind, ("spec", "template", "spec"))
    spec = _field(resource, *path)
    if isinstance(spec, dict):
        yield spec


def _manifest_images(source: str | TextIO, origin: str) -> Iterator[str]:
    try:
        for resource in yaml.safe_load_all(source):
            for spec in _pod_specs(resource):
                for field, path in (
                    ("containers", ("image",)),
                    ("initContainers", ("image",)),
                    ("ephemeralContainers", ("image",)),
                    ("volumes", ("image", "reference")),
                ):
                    entries = spec.get(field)
                    if isinstance(entries, list):
                        for entry in entries:
                            ref = _field(entry, *path)
                            if isinstance(ref, str):
                                yield ref
    except yaml.YAMLError as exc:
        raise ValueError(f"{origin}: {exc}") from exc


def resolve_image_refs(
    target: ExecutionTarget,
    template: EnvironmentTemplate,
    charts: Sequence[ChartRef],
    application_manifests: Sequence[Path],
) -> tuple[str, ...]:
    """Images in local and rendered workloads, plus explicitly named runtime images."""
    refs = {ref for app in template.applications.values() for ref in app.runtime_images}
    for path in application_manifests:
        with path.open(encoding="utf-8") as source:
            refs.update(_manifest_images(source, str(path)))
    for chart in charts:
        app = template.applications.get(chart.name)
        manifest = helm.render_application(target, chart, app.values if app else {})
        refs.update(_manifest_images(manifest, chart.name))
    for name, service in template.services.items():
        if isinstance(service, HelmService):
            manifest = helm.render_service(target, name, service)
            refs.update(_manifest_images(manifest, name))
        elif isinstance(service, CnpgService):
            if service.image_catalog is not None:
                refs.add(service.image_catalog.image)
            elif isinstance(image := service.spec.get("imageName"), str) and image:
                refs.add(image)
            else:
                LOG.warning(
                    "services.%s: PostgreSQL image is not known before provisioning; skipping its warm-up",
                    name,
                )
    return tuple(sorted(refs))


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


def _warm_up_manifest(target: ExecutionTarget, refs: Sequence[str]) -> KubernetesObject:
    """A DaemonSet with a Pod on each node, ready once every ref is pulled there.

    Each ref is an image volume, so the kubelet pulls it with the node's
    credentials and naming, as it will for the workload, without running it.
    The Pods tolerate every taint: a new cluster's nodes are tainted until they
    are ready, and that must not decide which nodes are warmed.
    """
    labels = {"app.kubernetes.io/name": _WARM_UP}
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


def _warm_up_warnings(
    events: Sequence[Event], pods: Sequence[Pod], daemonset_uid: str
) -> list[tuple[str, Event]]:
    """Every warning on the warm-up DaemonSet or its Pods, with where it arose.

    The DaemonSet's own warnings, such as FailedCreate, are the only report when
    no Pod exists to carry an event.
    """
    pod_origins = {
        pod.metadata.uid: pod.spec.nodeName or pod.metadata.name for pod in pods
    }
    warnings: list[tuple[str, Event]] = []
    for event in events:
        involved = event.involvedObject
        if involved.kind == "DaemonSet" and involved.uid == daemonset_uid:
            warnings.append((f"daemonset/{_WARM_UP}", event))
        elif involved.kind == "Pod" and involved.uid in pod_origins:
            warnings.append((pod_origins[involved.uid], event))
    return warnings


def _is_pod_pull_failure(event: Event) -> bool:
    if event.involvedObject.kind != "Pod":
        return False
    return any(message in event.message for message in _PULL_FAILURE_MESSAGES)


def _has_permanent_pull_error(event: Event) -> bool:
    return any(signal in event.message for signal in _PERMANENT_PULL_FAILURES)


def _warning_report(warnings: Sequence[tuple[str, Event]]) -> str:
    if not warnings:
        return "  no warnings reported"
    lines = []
    for origin, event in warnings:
        detail = f"{event.reason}: {event.message}" if event.reason else event.message
        lines.append(f"  {origin}: {detail}")
    return "\n".join(lines)


def warm_up_images(target: ExecutionTarget, refs: Sequence[str]) -> None:
    """Pull every ref onto each of the nodes, before anything waits on them.

    Each call starts a fresh attempt, so nothing left by an earlier attempt is
    read as this one's. The DaemonSet is deleted once every node has a ready Pod;
    on failure it stays, with the Pods and events that say which image failed.
    """
    if not refs:
        return
    # A Kind node may not have registered with Kubernetes yet.
    expected_nodes = set(kind.workload_nodes(target))
    print(
        f"Warming {len(refs)} images before provisioning services and applications",
        file=sys.stderr,
        flush=True,
    )
    daemonset_uid = _start_fresh_warm_up(target, refs)
    _wait_for_warm_up(target, daemonset_uid, expected_nodes)

    # Only clean up after success; failed Pods and their events are diagnostic evidence.
    kubernetes.kubectl(
        target, "delete", f"daemonset/{_WARM_UP}", f"--namespace={target.namespace}"
    )


def _start_fresh_warm_up(target: ExecutionTarget, refs: Sequence[str]) -> str:
    """Wait for the previous DaemonSet and its Pods to be deleted, then return the new UID."""
    kubernetes.kubectl(
        target,
        "delete",
        f"daemonset/{_WARM_UP}",
        f"--namespace={target.namespace}",
        "--ignore-not-found",
        "--cascade=foreground",
        "--wait",
        "--timeout=60s",
    )
    manifest = _warm_up_manifest(target, refs)
    result = kubernetes.kubectl(
        target,
        "apply",
        "-f",
        "-",
        "--output=jsonpath={.metadata.uid}",
        input=yaml.safe_dump(manifest),
        capture_stdout=True,
    )
    return result.stdout.strip()


def _wait_for_warm_up(
    target: ExecutionTarget, daemonset_uid: str, expected_nodes: set[str]
) -> None:
    deadline = time.monotonic() + _WARM_UP_TIMEOUT_SECONDS
    while True:
        candidates = kubernetes.observe_pods(target, _WARM_UP_SELECTOR)
        pods = [pod for pod in candidates if pod.is_controlled_by(daemonset_uid)]
        ready_nodes = {pod.spec.nodeName for pod in pods if pod.ready}
        missing_nodes = expected_nodes - ready_nodes
        if not missing_nodes:
            return

        events = kubernetes.observe_warning_events(target)
        warnings = _warm_up_warnings(events, pods, daemonset_uid)
        pull_failures = [
            (origin, event) for origin, event in warnings if _is_pod_pull_failure(event)
        ]
        if any(_has_permanent_pull_error(event) for _origin, event in pull_failures):
            raise ZepDevError(
                f"Images cannot be pulled:\n{_warning_report(pull_failures)}"
            )

        if time.monotonic() >= deadline:
            raise ZepDevError(
                f"Images not pulled within {_WARM_UP_TIMEOUT_SECONDS // 60} minutes "
                f"on {', '.join(sorted(missing_nodes))}:\n{_warning_report(warnings)}"
            )
        time.sleep(_WARM_UP_POLL_SECONDS)
