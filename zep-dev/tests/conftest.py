import os
from pathlib import Path
from types import ModuleType

import pytest

from tests.support.execution import FakeExecute, FakeExecuteFactory
from tests.support.slack import FakeSlack
from zep_dev.development_environments import kind
from zep_dev.infrastructure import registry, tools


@pytest.fixture(autouse=True)
def ambient_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test probes a container engine, dumps a cluster, reads this machine's
    inotify limits, or writes ~/.cache."""
    monkeypatch.setenv("KIND_EXPERIMENTAL_PROVIDER", "podman")
    # As on a host without Linux inotify sysctls, so creation tests pass on a CI runner
    # with low limits. test_kind_host_limits.py points this at limits of its own.
    monkeypatch.setattr(kind, "INOTIFY_SYSCTLS", tmp_path / "no-inotify-sysctls")
    monkeypatch.delenv("CI_DUMP_DEBUG", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.fixture
def cli_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate CLI startup and restore variables it changes directly."""
    bin_dir = tmp_path / "cli-bin"
    bin_dir.mkdir()
    monkeypatch.setattr("zep_dev.cli.get_bin_dir", lambda: bin_dir)
    monkeypatch.setattr(tools, "get_bin_dir", lambda: bin_dir)
    # Register restoration before Click callbacks mutate os.environ.
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.delenv("HELM_REGISTRY_CONFIG", raising=False)
    monkeypatch.setattr(registry, "REGISTRY_CONFIG_PATHS", ())


@pytest.fixture
def fake_execute(
    monkeypatch: pytest.MonkeyPatch,
) -> FakeExecuteFactory:
    def _install(module: ModuleType) -> FakeExecute:
        fake = FakeExecute()
        monkeypatch.setattr(module, "execute", fake)
        return fake

    return _install


@pytest.fixture
def fake_slack() -> FakeSlack:
    return FakeSlack()
