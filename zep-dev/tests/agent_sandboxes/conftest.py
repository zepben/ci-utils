import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.support.git import init_repository
from tests.support.openshell import IMAGE, FakeOpenShell
from tests.support.replace import replace
from zep_dev.agent_sandboxes import openshell, openshell_gateway, sandbox_image
from zep_dev.agent_sandboxes.spec import SandboxImage


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """No test reads the Developer's HOME, OpenShell CLI config or zep-dev state.

    The state directory is short, because the OpenShell gateway's driver socket under it
    must fit a Unix socket path; pytest's tmp_path does not.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="zd-") as state:
        monkeypatch.setenv("XDG_STATE_HOME", state)
        yield home


@pytest.fixture
def fake_openshell(monkeypatch: pytest.MonkeyPatch) -> FakeOpenShell:
    fake = FakeOpenShell()
    replace(monkeypatch, openshell_gateway.ensure_running)(fake.ensure_running)
    replace(monkeypatch, openshell.list_sandboxes)(fake.list_sandboxes)
    replace(monkeypatch, openshell.find_sandbox)(fake.find_sandbox)
    replace(monkeypatch, openshell.provider_names)(fake.provider_names)
    replace(monkeypatch, openshell.create_provider)(fake.create_provider)
    replace(monkeypatch, openshell.create_sandbox)(fake.create_sandbox)
    replace(monkeypatch, openshell.wait_until_ready)(fake.wait_until_ready)
    replace(monkeypatch, openshell.wait_for_vm)(fake.wait_for_vm)
    replace(monkeypatch, openshell.report)(fake.report)
    replace(monkeypatch, openshell.ssh_config)(fake.ssh_config)
    replace(monkeypatch, openshell.delete_sandbox)(fake.delete_sandbox)
    replace(monkeypatch, sandbox_image.resolve)(
        lambda ref: SandboxImage(ref=ref, id=IMAGE.id)
    )
    return fake


@pytest.fixture
def checkout(isolated_home: Path) -> Path:
    return init_repository(isolated_home / "git" / "hcs")
