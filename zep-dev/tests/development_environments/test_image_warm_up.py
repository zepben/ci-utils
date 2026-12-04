from collections.abc import Sequence
from pathlib import Path

import pytest
import yaml

from tests.support.clock import FakeClock
from tests.support.execution import FakeExecute, FakeExecuteFactory
from zep_dev.development_environments import helm, image_warm_up, kubernetes
from zep_dev.development_environments.chart_sources import VersionChartRef
from zep_dev.development_environments.kubernetes import Event, Pod
from zep_dev.development_environments.target import execution_target
from zep_dev.development_environments.templates import EnvironmentTemplate
from zep_dev.errors import ZepDevError


def test_image_refs_are_strings_under_image_keys_at_any_depth() -> None:
    documents = [
        {"spec": {"containers": [{"image": " ghcr.io/example/app:1 "}]}},
        {"image": {"repository": "ghcr.io/example/app", "tag": ""}},
        {"image": ""},
        None,
    ]
    assert image_warm_up._image_refs(documents) == {"ghcr.io/example/app:1"}


def test_required_images_include_rendered_charts_and_template_images(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    template = EnvironmentTemplate.model_validate(
        {
            "metadata": {"name": "integration"},
            "distribution": "distribution.yaml",
            "cluster": {
                "kind": {
                    "kind": "Cluster",
                    "apiVersion": "kind.x-k8s.io/v1alpha4",
                    "nodes": [{"role": "control-plane", "image": "kindest/node:v1"}],
                }
            },
            "services": {
                "operator": {
                    "type": "helm",
                    "chart": "cloudnative-pg",
                    "repository": "https://example.org/charts",
                    "version": "1",
                },
                "crds": {"type": "raw", "manifests": ["https://example.org/a.yaml"]},
                "database": {
                    "type": "cnpg",
                    "database": "eas",
                    "owner": "eas",
                    "password": "development",
                    "image_catalog": {"major": 18, "image": "postgres:18"},
                    "spec": {},
                },
            },
            "applications": {
                "eas": {"values": {"worker": {"image": "ghcr.io/example/worker:1"}}}
            },
        }
    )
    calls = (
        fake_execute(helm)
        .on("helm", "template", "eas", stdout="image: ghcr.io/example/eas:1\n")
        .on(
            "helm",
            "template",
            "operator",
            stdout="---\nkind: CustomResourceDefinition\n---\nimage: ghcr.io/cnpg:1\n",
        )
    )
    charts = [VersionChartRef(name="eas", version="1.0", source="version")]

    refs = image_warm_up.resolve_image_refs(target, template, charts)

    assert refs == (
        "ghcr.io/cnpg:1",
        "ghcr.io/example/eas:1",
        "ghcr.io/example/worker:1",
        "postgres:18",
    )
    assert [call.args[2] for call in calls.calls] == ["eas", "operator"]


WORKERS = ("zep-dev-integration-worker", "zep-dev-integration-worker2")


def test_warm_up_pins_a_pod_to_each_selected_node_whatever_its_taints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    refs = ("ghcr.io/example/eas:1", "postgres:18@sha256:abc")
    calls, _clock = warm_up
    observe(
        monkeypatch,
        [
            [
                pod("warm-a", WORKERS[0], ready=True),
                pod("warm-b", WORKERS[1], ready=True),
            ]
        ],
    )

    image_warm_up.warm_up_images(target, refs, WORKERS)

    [apply] = [call for call in calls.calls if call.args[3:6] == ("apply", "-f", "-")]
    content = apply.kwargs["input"]
    assert isinstance(content, str)
    manifest = yaml.safe_load(content)
    assert manifest["apiVersion"] == "apps/v1"
    assert manifest["kind"] == "DaemonSet"
    assert manifest["metadata"]["namespace"] == target.namespace
    assert (
        manifest["spec"]["selector"]["matchLabels"]
        == manifest["spec"]["template"]["metadata"]["labels"]
        == {"app.kubernetes.io/name": "zep-dev-warm-up"}
    )
    pod_spec = manifest["spec"]["template"]["spec"]
    assert pod_spec["tolerations"] == [{"operator": "Exists"}]
    terms = pod_spec["affinity"]["nodeAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]["nodeSelectorTerms"]
    assert terms == [
        {
            "matchExpressions": [
                {
                    "key": "kubernetes.io/hostname",
                    "operator": "In",
                    "values": list(WORKERS),
                }
            ]
        }
    ]
    [container] = pod_spec["containers"]
    assert container["image"] == "registry.k8s.io/pause:3.10"
    assert [volume["image"] for volume in pod_spec["volumes"]] == [
        {"reference": ref, "pullPolicy": "IfNotPresent"} for ref in refs
    ]
    mounted = {mount["name"] for mount in container["volumeMounts"]}
    assert mounted == {volume["name"] for volume in pod_spec["volumes"]}


@pytest.mark.parametrize(
    ("message", "permanent"),
    [
        ("Error: InvalidImageName", True),
        (
            'Failed to pull image "ghcr.io/x:1": rpc error: code = NotFound desc = x',
            True,
        ),
        (
            'Failed to pull image "docker.io/x:1": pull access denied, repository '
            "does not exist or may require authorization",
            True,
        ),
        (
            "(combined from similar events): Failed to pull image "
            '"ghcr.io/x:1": rpc error: code = NotFound desc = x',
            True,
        ),
        (
            'Failed to pull image "x": dial tcp: lookup registry-1.docker.io: i/o timeout',
            False,
        ),
        ('Failed to pull image "x": 429 toomanyrequests', False),
    ],
    ids=[
        "malformed",
        "not-found",
        "docker-hub-denied",
        "merged",
        "network",
        "rate-limit",
    ],
)
def test_only_pulls_retrying_cannot_fix_are_permanent(
    message: str, permanent: bool
) -> None:
    event = Event.model_validate({"involvedObject": {"name": "p"}, "message": message})
    assert image_warm_up._is_permanent_pull_failure(event) is permanent


def pod(name: str, node: str, *, ready: bool) -> Pod:
    return Pod.model_validate(
        {
            "metadata": {"name": name},
            "spec": {"nodeName": node},
            "status": {"conditions": [{"type": "Ready", "status": str(ready)}]},
        }
    )


def event(pod_name: str, message: str) -> Event:
    return Event.model_validate(
        {"involvedObject": {"name": pod_name}, "reason": "Failed", "message": message}
    )


@pytest.fixture
def warm_up(
    monkeypatch: pytest.MonkeyPatch, fake_execute: FakeExecuteFactory
) -> tuple[FakeExecute, FakeClock]:
    clock = FakeClock()
    monkeypatch.setattr(image_warm_up, "time", clock)
    return fake_execute(kubernetes).on("kubectl"), clock


def observe(
    monkeypatch: pytest.MonkeyPatch,
    polls: Sequence[Sequence[Pod]],
    events: Sequence[Event] = (),
) -> None:
    """Each poll sees the next Pods; the last repeats."""
    remaining = list(polls)
    monkeypatch.setattr(
        kubernetes,
        "observe_pods",
        lambda *_args: remaining.pop(0) if len(remaining) > 1 else remaining[0],
    )
    monkeypatch.setattr(kubernetes, "observe_warning_events", lambda *_args: events)


def subcommands(calls: FakeExecute) -> list[str]:
    return [call.args[3] for call in calls.calls]


def run_warm_up(
    tmp_path: Path, refs: Sequence[str] = ("ghcr.io/example/eas:1",)
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    image_warm_up.warm_up_images(target, refs, WORKERS)


def test_warm_up_waits_for_a_ready_pod_on_every_selected_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    calls, clock = warm_up
    observe(
        monkeypatch,
        [
            # The second worker was still tainted when the first Pod became ready.
            [pod("warm-a", WORKERS[0], ready=True)],
            [
                pod("warm-a", WORKERS[0], ready=True),
                pod("warm-a-extra", WORKERS[0], ready=True),
            ],
            [
                pod("warm-a", WORKERS[0], ready=True),
                pod("warm-b", WORKERS[1], ready=False),
            ],
            [
                pod("warm-a", WORKERS[0], ready=True),
                pod("warm-b", WORKERS[1], ready=True),
            ],
        ],
    )

    run_warm_up(tmp_path)

    assert subcommands(calls) == ["delete", "apply", "delete"]
    assert clock.now == 115.0


def test_each_warm_up_replaces_any_earlier_attempt_before_applying(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    calls, _clock = warm_up
    # A failed earlier attempt left an event naming its own Pod.
    stale = event("warm-old", 'Failed to pull image "x": code = NotFound desc = x')
    observe(
        monkeypatch,
        [
            [
                pod("warm-a", WORKERS[0], ready=True),
                pod("warm-b", WORKERS[1], ready=False),
            ],
            [
                pod("warm-a", WORKERS[0], ready=True),
                pod("warm-b", WORKERS[1], ready=True),
            ],
        ],
        [stale],
    )

    run_warm_up(tmp_path)

    first = calls.calls[0].args
    assert first[3:5] == ("delete", "daemonset/zep-dev-warm-up")
    assert {"--ignore-not-found", "--cascade=foreground", "--wait"} <= set(first)
    assert subcommands(calls) == ["delete", "apply", "delete"]


@pytest.mark.parametrize(
    "permanent_failure",
    [
        'Failed to pull image "ghcr.io/x:typo": code = NotFound desc = x',
        "Error: InvalidImageName",
    ],
    ids=["not-found", "malformed"],
)
def test_permanent_pull_failure_is_not_hidden_by_retryable_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
    permanent_failure: str,
) -> None:
    calls, clock = warm_up
    pulling = [
        pod("warm-a", WORKERS[0], ready=False),
        pod("warm-b", WORKERS[1], ready=True),
    ]
    observe(
        monkeypatch,
        [pulling],
        [
            event("warm-a", permanent_failure),
            event(
                "warm-a", 'Failed to pull image "registry.invalid/y:1": no such host'
            ),
            event("warm-a", "Back-off pulling image"),
        ],
    )

    with pytest.raises(ZepDevError) as raised:
        run_warm_up(tmp_path, ("ghcr.io/x:typo", "registry.invalid/y:1"))

    report = str(raised.value)
    assert f"{WORKERS[0]}: {permanent_failure}" in report
    assert "registry.invalid/y:1" in report
    assert "Back-off" not in report
    assert subcommands(calls) == ["delete", "apply"]
    assert clock.now == 100.0


def test_retryable_failures_wait_until_the_timeout_and_name_the_missing_nodes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    calls, clock = warm_up
    observe(
        monkeypatch,
        [
            [
                pod("warm-a", WORKERS[0], ready=True),
                pod("warm-b", WORKERS[1], ready=False),
            ]
        ],
        [event("warm-b", 'Failed to pull image "x": dial tcp: i/o timeout')],
    )

    with pytest.raises(
        ZepDevError, match=f"not pulled within 30 minutes on {WORKERS[1]}:"
    ):
        run_warm_up(tmp_path)

    assert subcommands(calls) == ["delete", "apply"]
    assert clock.now == 100.0 + 30 * 60


def test_warm_up_without_images_touches_nothing(
    tmp_path: Path, warm_up: tuple[FakeExecute, FakeClock]
) -> None:
    calls, _clock = warm_up

    run_warm_up(tmp_path, ())

    assert calls.calls == []
