import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.support.execution import FakeExecuteFactory
from zep_dev.development_environments import kubernetes
from zep_dev.development_environments.target import execution_target


def test_sensitive_kubectl_failure_hides_payload(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    calls = fake_execute(kubernetes).on(
        "kubectl", returncode=1, stderr="invalid secret TOKEN=private-value"
    )
    with pytest.raises(subprocess.CalledProcessError) as failure:
        kubernetes.kubectl(
            target, "apply", "-f", "-", input="TOKEN=private-value", sensitive=True
        )
    assert failure.value.cmd == ["kubectl", "<sensitive input>"]
    assert failure.value.stdout is None
    assert failure.value.stderr is None
    assert "private-value" not in str(failure.value)
    [apply] = calls.calls
    assert "private-value" not in repr(apply.args)
    assert apply.kwargs["input"] == "TOKEN=private-value"


def test_service_address_host_is_cluster_dns_name() -> None:
    address = kubernetes.ServiceAddress("eas-db-rw", "databases", 5432)
    assert address.host == "eas-db-rw.databases.svc.cluster.local"


def test_pods_report_their_name_node_and_readiness(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    output = {
        "items": [
            {
                "metadata": {"name": "pod-a", "uid": "uid-pod-a"},
                "spec": {"nodeName": "node-a"},
                "status": {"conditions": [{"type": "Ready", "status": "True"}]},
            },
            {
                "metadata": {"name": "pod-b", "uid": "uid-pod-b"},
                "spec": {"nodeName": "node-b"},
                "status": {
                    "conditions": [
                        {"type": "PodReadyToStartContainers", "status": "True"},
                        {"type": "Ready", "status": "False"},
                    ]
                },
            },
            {"metadata": {"name": "pod-c", "uid": "uid-pod-c"}},
        ]
    }
    calls = fake_execute(kubernetes).on("kubectl", stdout=json.dumps(output))

    pods = kubernetes.observe_pods(target, "app=example")

    assert [(p.metadata.name, p.spec.nodeName, p.ready) for p in pods] == [
        ("pod-a", "node-a", True),
        ("pod-b", "node-b", False),
        ("pod-c", "", False),
    ]
    [get] = calls.calls
    assert get.args[3:5] == ("get", "pods")
    assert "--selector=app=example" in get.args
    assert "--output=json" in get.args
    assert f"--namespace={target.namespace}" in get.args
    assert "--request-timeout=10s" in get.args
    assert get.kwargs["timeout"] == 15


def test_warning_events_are_read_for_the_namespace_with_a_bounded_request(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    output = {
        "items": [
            {
                "involvedObject": {"name": "pod-a", "kind": "Pod"},
                "reason": "Failed",
                "message": 'Failed to pull image "x"',
                "count": 2,
            }
        ]
    }
    calls = fake_execute(kubernetes).on("kubectl", stdout=json.dumps(output))

    [event] = kubernetes.observe_warning_events(target)

    assert (event.involvedObject.name, event.message) == (
        "pod-a",
        'Failed to pull image "x"',
    )
    [get] = calls.calls
    assert get.args[3:5] == ("get", "events")
    assert "--output=json" in get.args
    assert "--field-selector=type=Warning" in get.args
    assert f"--namespace={target.namespace}" in get.args
    assert "--request-timeout=10s" in get.args
    assert get.kwargs["timeout"] == 15


@pytest.mark.parametrize(
    ("observe", "stdout"),
    [
        (lambda target: kubernetes.observe_pods(target, "a=b"), '{"items": [{}]}'),
        (kubernetes.observe_warning_events, '{"items": [{}]}'),
    ],
    ids=["pods", "events"],
)
def test_invalid_observations_are_reported_as_value_errors(
    tmp_path: Path,
    fake_execute: FakeExecuteFactory,
    observe: Callable[[Any], object],
    stdout: str,
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    fake_execute(kubernetes).on("kubectl", stdout=stdout)

    with pytest.raises(ValueError, match="Kubernetes returned invalid"):
        observe(target)
