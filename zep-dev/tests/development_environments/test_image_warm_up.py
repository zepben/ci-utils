from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.support.charts import renders_manifests
from tests.support.clock import FakeClock
from tests.support.execution import FakeExecute, FakeExecuteFactory
from zep_dev.development_environments import helm, image_warm_up, kind, kubernetes
from zep_dev.development_environments.chart_sources import VersionChartRef
from zep_dev.development_environments.kubernetes import Event, Pod
from zep_dev.development_environments.target import execution_target
from zep_dev.development_environments.templates import EnvironmentTemplate
from zep_dev.errors import ZepDevError


def test_local_manifests_warm_workloads_but_not_config_map_data(
    tmp_path: Path, basic_template: dict[str, Any]
) -> None:
    manifest = tmp_path / "batch.yaml"
    manifest.write_text(
        """\
apiVersion: v1
kind: List
metadata: {annotations: {helm.sh/hook: pre-delete}}
items:
- apiVersion: batch/v1
  kind: CronJob
  spec:
    jobTemplate:
      spec:
        template:
          spec:
            initContainers: [{name: init, image: 'init:1'}]
            containers: [{name: app, image: 'batch:1'}]
            volumes: [{name: data, image: {reference: 'assets:1'}}]
---
apiVersion: v1
kind: ConfigMap
metadata: {name: artwork}
data: {image: product-logo.svg}
""",
        encoding="utf-8",
    )
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    template = EnvironmentTemplate.model_validate(basic_template)

    assert image_warm_up.resolve_image_refs(target, template, [], [manifest]) == (
        "assets:1",
        "batch:1",
        "init:1",
    )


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
                    "config_maps_from_file": [
                        {"name": "assets", "from_file": {"image": "assets/logo.png"}}
                    ],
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
                "eas": {
                    "runtime_images": ["ghcr.io/example/worker:1"],
                    "values": {"disabledJob": {"enabled": False, "image": "unused:1"}},
                }
            },
        }
    )

    calls = (
        fake_execute(helm)
        .on(
            "helm",
            "template",
            "eas",
            hook=renders_manifests(
                "---\nkind: Deployment\nspec: {template: {spec: {containers: [{name: eas, image: 'ghcr.io/example/eas:1'}]}}}\n",
            ),
        )
        .on(
            "helm",
            "template",
            "operator",
            hook=renders_manifests(
                "---\nkind: CustomResourceDefinition\n",
                "---\nkind: Pod\nspec: {containers: [{name: operator, image: 'ghcr.io/cnpg:1'}]}\n",
            ),
        )
    )
    charts = [VersionChartRef(name="eas", version="1.0", source="version")]

    refs = image_warm_up.resolve_image_refs(target, template, charts, [])

    assert refs == (
        "ghcr.io/cnpg:1",
        "ghcr.io/example/eas:1",
        "ghcr.io/example/worker:1",
        "postgres:18",
    )
    assert [call.args[2] for call in calls.calls] == ["eas", "operator"]


@pytest.mark.parametrize(
    "spec,expected",
    [
        ({}, ()),
        ({"imageName": "example.org/pg:18"}, ("example.org/pg:18",)),
        ({"imageCatalogRef": {"name": "external"}}, ()),
    ],
)
def test_cnpg_without_local_catalog_warns_only_for_an_unknown_image(
    tmp_path: Path,
    basic_template: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    spec: dict[str, object],
    expected: tuple[str, ...],
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    template = EnvironmentTemplate.model_validate(
        basic_template
        | {
            "services": {
                "eas-db": {
                    "type": "cnpg",
                    "database": "eas",
                    "owner": "eas",
                    "password": "development",
                    "spec": spec,
                }
            }
        }
    )

    refs = image_warm_up.resolve_image_refs(target, template, [], [])

    assert refs == expected
    assert ("services.eas-db: PostgreSQL image is not known" in caplog.text) == (
        not expected
    )


WORKERS = ("zep-dev-integration-worker", "zep-dev-integration-worker2")


def test_warm_up_daemonset_mounts_every_image_and_tolerates_all_taints(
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

    image_warm_up.warm_up_images(target, refs)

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
    assert image_warm_up._has_permanent_pull_error(event("p", message)) is permanent


def pod(
    name: str, node: str, *, ready: bool, controller_uid: str = "current-uid"
) -> Pod:
    return Pod.model_validate(
        {
            "metadata": {
                "name": name,
                "uid": f"uid-{name}",
                "ownerReferences": [{"uid": controller_uid, "controller": True}],
            },
            "spec": {"nodeName": node},
            "status": {"conditions": [{"type": "Ready", "status": str(ready)}]},
        }
    )


def event(
    name: str, message: str, *, kind: str = "Pod", uid: str = "", reason: str = "Failed"
) -> Event:
    return Event.model_validate(
        {
            "involvedObject": {"name": name, "kind": kind, "uid": uid or f"uid-{name}"},
            "reason": reason,
            "message": message,
        }
    )


@pytest.fixture
def warm_up(
    fake_execute: FakeExecuteFactory, warm_up_clock: FakeClock
) -> tuple[FakeExecute, FakeClock]:
    fake_execute(kind).on("kind", "get", "nodes", stdout="\n".join(WORKERS))
    return fake_execute(kubernetes).on("kubectl", stdout="current-uid"), warm_up_clock


def observe(
    monkeypatch: pytest.MonkeyPatch,
    polls: Sequence[Sequence[Pod]],
    events: Sequence[Event] = (),
) -> list[Sequence[Pod]]:
    """Return the unconsumed snapshots. After the last poll, repeat its Pods."""
    remaining = list(polls)
    monkeypatch.setattr(
        kubernetes,
        "observe_pods",
        lambda *_args: remaining.pop(0) if remaining else polls[-1],
    )
    monkeypatch.setattr(kubernetes, "observe_warning_events", lambda *_args: events)
    return remaining


def subcommands(calls: FakeExecute) -> list[str]:
    return [call.args[3] for call in calls.calls]


def run_warm_up(
    tmp_path: Path, refs: Sequence[str] = ("ghcr.io/example/eas:1",)
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    image_warm_up.warm_up_images(target, refs)


def test_warm_up_waits_for_a_ready_pod_on_every_selected_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    calls, _clock = warm_up
    remaining = observe(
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
    assert not remaining


@pytest.mark.usefixtures("warm_up")
def test_another_controllers_ready_pod_and_warnings_do_not_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = pod("first", WORKERS[0], ready=True)
    foreign = pod("other", WORKERS[1], ready=True, controller_uid="other-uid")
    remaining = observe(
        monkeypatch,
        [
            [first, foreign, pod("second", WORKERS[1], ready=False)],
            [first, foreign, pod("second", WORKERS[1], ready=True)],
        ],
        [event("other", "Error: InvalidImageName")],
    )

    run_warm_up(tmp_path)

    assert not remaining


def test_each_warm_up_replaces_any_earlier_attempt_before_applying(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    calls, _clock = warm_up
    # Kubernetes retained an event for an earlier Pod with the same name.
    stale = event(
        "warm-a",
        'Failed to pull image "x": code = NotFound desc = x',
        uid="previous-pod-uid",
    )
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
    assert f"{WORKERS[0]}: Failed: {permanent_failure}" in report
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


def test_timeout_reports_daemonset_warnings_when_no_pod_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    _calls, clock = warm_up
    observe(
        monkeypatch,
        [[]],
        [
            event(
                "zep-dev-warm-up",
                'Error creating: pods "x" is forbidden: exceeded quota',
                kind="DaemonSet",
                uid="current-uid",
                reason="FailedCreate",
            ),
            event(
                "zep-dev-warm-up",
                "unrelated previous attempt",
                kind="DaemonSet",
                uid="previous-uid",
            ),
            event("unrelated-pod", "unrelated"),
        ],
    )

    with pytest.raises(ZepDevError) as raised:
        run_warm_up(tmp_path)

    report = str(raised.value)
    assert "daemonset/zep-dev-warm-up: FailedCreate: Error creating: pods" in report
    assert "exceeded quota" in report
    assert "unrelated" not in report
    assert clock.now == 100.0 + 30 * 60


def test_timeout_reports_pod_warnings_that_are_not_pull_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    observe(
        monkeypatch,
        [
            [
                pod("warm-a", WORKERS[0], ready=False),
                pod("warm-b", WORKERS[1], ready=True),
            ]
        ],
        [
            event(
                "warm-a",
                "0/3 nodes are available: Insufficient memory",
                reason="FailedScheduling",
            )
        ],
    )

    with pytest.raises(ZepDevError) as raised:
        run_warm_up(tmp_path)

    assert f"{WORKERS[0]}: FailedScheduling: 0/3 nodes are available" in str(
        raised.value
    )


def test_non_pull_warnings_are_never_permanent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warm_up: tuple[FakeExecute, FakeClock],
) -> None:
    _calls, clock = warm_up
    observe(
        monkeypatch,
        [
            [
                pod("warm-a", WORKERS[0], ready=False),
                pod("warm-b", WORKERS[1], ready=True),
            ]
        ],
        [
            event(
                "zep-dev-warm-up",
                "Failed to pull image: pull access denied",
                kind="DaemonSet",
                uid="current-uid",
            )
        ],
    )

    with pytest.raises(ZepDevError, match="not pulled within"):
        run_warm_up(tmp_path)

    assert clock.now == 100.0 + 30 * 60


def test_warm_up_without_images_touches_nothing(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    kind_calls = fake_execute(kind)
    kube_calls = fake_execute(kubernetes)
    run_warm_up(tmp_path, ())

    assert kind_calls.calls == kube_calls.calls == []
