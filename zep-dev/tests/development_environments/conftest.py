import base64
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Unpack

import pytest
import yaml

from tests.support.clock import FakeClock
from tests.support.execution import FakeExecute, FakeExecuteFactory
from tests.support.fixtures import (
    BindingsPayload,
    DistributionPayload,
    PrepareKind,
    WriteBindings,
    WriteDistribution,
)
from tests.support.git import init_repository
from tests.support.resolvers import RecordingChartResolver
from zep_dev.development_environments import (
    chart_sources,
    helm,
    image_warm_up,
    kind,
    kubernetes,
    lifecycle,
    secrets,
)
from zep_dev.development_environments.target import execution_target

WARMED_UP = json.dumps(
    {
        "items": [
            {
                "metadata": {
                    "name": f"zep-dev-warm-up-{node}",
                    "uid": f"pod-uid-{node}",
                    "ownerReferences": [{"controller": True, "uid": "warm-up-uid"}],
                },
                "spec": {"nodeName": f"zep-dev-integration-{node}"},
                "status": {"conditions": [{"type": "Ready", "status": "True"}]},
            }
            for node in ("control-plane", "worker")
        ]
    }
)


@pytest.fixture
def write_template(tmp_path: Path) -> Callable[[dict[str, Any]], Path]:
    def write(body: dict[str, Any]) -> Path:
        path = tmp_path / "template.yaml"
        path.write_text(yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
        return path

    return write


@pytest.fixture
def basic_template() -> dict[str, Any]:
    return {
        "metadata": {"name": "integration"},
        "cluster": {
            "kind": {
                "kind": "Cluster",
                "apiVersion": "kind.x-k8s.io/v1alpha4",
                "nodes": [{"role": "control-plane"}, {"role": "worker"}],
            }
        },
    }


@pytest.fixture
def state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep operational files and Bindings discovery inside the test directory."""
    root = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ZEP_DEV_BINDINGS", raising=False)
    monkeypatch.chdir(tmp_path)
    return root


@pytest.fixture
def prepare_kind(fake_execute: FakeExecuteFactory, state_home: Path) -> PrepareKind:
    def install(
        *,
        present: bool = False,
        name: str = "integration",
        nodes: Sequence[str] = ("control-plane", "worker"),
    ) -> FakeExecute:
        def write_kubeconfig(args: tuple[str, ...], _kwargs: dict[str, object]) -> None:
            path = Path(args[args.index("--kubeconfig") + 1])
            path.write_text("targeted kubeconfig", encoding="utf-8")

        return (
            fake_execute(kind)
            .on(
                "kind",
                "get",
                "clusters",
                "--quiet",
                stdout=f"zep-dev-{name}\n" if present else "",
            )
            .on("kind", "create", "cluster", hook=write_kubeconfig)
            .on("kind", "export", "kubeconfig", hook=write_kubeconfig)
            .on(
                "kind",
                "get",
                "nodes",
                stdout="".join(f"zep-dev-{name}-{node}\n" for node in nodes),
            )
        )

    return install


@pytest.fixture
def rendered_charts(fake_execute: FakeExecuteFactory) -> FakeExecute:
    """Preflight renders charts to list their images; these name none."""
    return fake_execute(helm).on("helm", "template")


@pytest.fixture
def prepare_kubectl(
    fake_execute: FakeExecuteFactory, state_home: Path
) -> Callable[[], FakeExecute]:
    """kubectl for the `integration` Environment, whose image warm-up completes."""

    def install() -> FakeExecute:
        target = execution_target("integration")
        command = (
            "kubectl",
            f"--kubeconfig={target.kubeconfig}",
            f"--context={target.context}",
        )
        return (
            fake_execute(kubernetes)
            .on(*command, "get", "pods", stdout=WARMED_UP)
            .on(*command, "get", "events", stdout='{"items": []}')
            .on(
                *command,
                "apply",
                "-f",
                "-",
                "--output=jsonpath={.metadata.uid}",
                stdout="warm-up-uid",
            )
            .on("kubectl")
        )

    return install


@pytest.fixture
def write_bindings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WriteBindings:
    def write(**groups: Unpack[BindingsPayload]) -> Path:
        path = tmp_path / "bindings.yaml"
        path.write_text(yaml.safe_dump(groups, sort_keys=False), encoding="utf-8")
        monkeypatch.setenv("ZEP_DEV_BINDINGS", str(path))
        return path

    return write


@pytest.fixture
def deployments_checkout(tmp_path: Path) -> Path:
    return init_repository(tmp_path / "deployments")


@pytest.fixture
def write_distribution(tmp_path: Path) -> WriteDistribution:
    def write(
        filename: str = "dist.yaml", **charts: Unpack[DistributionPayload]
    ) -> Path:
        path = tmp_path / filename
        path.write_text(
            yaml.safe_dump(
                {
                    "metadata": {"name": "platform-latest"},
                    "charts": charts or {"ewb": {"version": "1.0.0"}},
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        return path

    return write


@pytest.fixture(autouse=True)
def no_ambient_helm(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test runs the caller's Helm; a test that needs Helm fakes it."""
    monkeypatch.setattr(helm, "execute", FakeExecute())


@pytest.fixture(autouse=True)
def ambient_registry_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test reads the caller's registry configuration."""
    path = tmp_path_factory.mktemp("registry") / "auth.json"
    path.write_text('{"auths": {}}', encoding="utf-8")
    monkeypatch.setattr(secrets, "IMAGE_SECRET_PATHS", (path,))


@pytest.fixture
def unchecked_reuse_mounts(monkeypatch: pytest.MonkeyPatch) -> None:
    """For reuse tests about other rules; test_kind_targeting.py covers mount checks."""
    monkeypatch.setattr(kind, "validate_existing_node_mounts", lambda *_args: None)


@pytest.fixture
def chart_resolver(monkeypatch: pytest.MonkeyPatch) -> RecordingChartResolver:
    resolver = RecordingChartResolver()
    monkeypatch.setattr(lifecycle, "ChartResolver", lambda: resolver)
    return resolver


@pytest.fixture
def registry_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "auth.json"
    credential = base64.b64encode(b"test-user:test-password").decode()
    path.write_text(
        json.dumps({"auths": {"ghcr.io": {"auth": credential}}}), encoding="utf-8"
    )
    monkeypatch.setattr(secrets, "IMAGE_SECRET_PATHS", (path,))
    return path


@pytest.fixture(autouse=True)
def warm_up_clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """A warm-up that never completes must time out on a fake clock, not for 30 minutes."""
    clock = FakeClock()
    monkeypatch.setattr(image_warm_up, "time", clock)
    return clock


@pytest.fixture
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(chart_sources, "time", clock)
    return clock
