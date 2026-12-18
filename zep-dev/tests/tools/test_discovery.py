import shutil
import sys
import sysconfig
from pathlib import Path

import pytest

from zep_dev.infrastructure import tool_installation, tools


@pytest.fixture
def bin_dir() -> Path:
    d = tools.get_bin_dir()
    d.mkdir(parents=True)
    tools.get_record_dir().mkdir()
    return d


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace downloads with a stub executable; collect the names installed."""
    names: list[str] = []

    def install_stub(
        tool: tools.RequiredTool, bin_dir: Path, progress: object = None
    ) -> Path:
        names.append(tool.name)
        return install_fake_binary(tool, bin_dir)

    monkeypatch.setattr(tool_installation, "install_binary_tool", install_stub)
    return names


def install_fake_binary(tool: tools.RequiredTool, bin_dir: Path) -> Path:
    executable = bin_dir / tool.name
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    return executable


KIND = tools.TOOLS_BY_NAME["kind"]


def test_resolve_installs_a_missing_tool(bin_dir: Path, installed: list[str]) -> None:
    tool_installation.resolve("kind")

    assert installed == ["kind"]
    assert tool_installation.is_installed(KIND, bin_dir, tools.get_record_dir())


def test_resolve_reinstalls_a_tool_that_is_not_executable(
    bin_dir: Path, installed: list[str]
) -> None:
    (bin_dir / "kind").write_text("data")
    KIND.write_record(tools.get_record_dir())

    tool_installation.resolve("kind")

    assert installed == ["kind"]


def test_resolve_reinstalls_a_deleted_tool_whose_record_remains(
    bin_dir: Path, installed: list[str]
) -> None:
    KIND.write_record(tools.get_record_dir())

    tool_installation.resolve("kind")

    assert installed == ["kind"]


def test_resolve_keeps_the_tool_this_zep_dev_pins(
    bin_dir: Path, installed: list[str]
) -> None:
    install_fake_binary(KIND, bin_dir)
    KIND.write_record(tools.get_record_dir())

    tool_installation.resolve("kind")

    assert installed == []


def test_resolve_replaces_a_tool_installed_from_another_manifest(
    bin_dir: Path, installed: list[str]
) -> None:
    install_fake_binary(KIND, bin_dir)
    KIND.model_copy(update={"version": "v0.0.1"}).write_record(tools.get_record_dir())

    tool_installation.resolve("kind")

    assert installed == ["kind"]
    assert KIND.is_recorded(tools.get_record_dir())


def test_resolve_refuses_an_unmanaged_tool(installed: list[str]) -> None:
    with pytest.raises(Exception, match="Failed to locate tool"):
        tool_installation.resolve("nosuch")

    assert installed == []


@pytest.mark.parametrize("in_virtualenv", [True, False], ids=["virtualenv", "system"])
def test_tool_location_does_not_depend_on_the_virtualenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_virtualenv: bool
) -> None:
    cache = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "python"))
    prefix = (
        tmp_path / "application" / ".venv" if in_virtualenv else tmp_path / "python"
    )
    monkeypatch.setattr(sys, "prefix", str(prefix))

    assert tools.get_tools_dir() == cache / "zep-dev/tools"
    assert tools.get_bin_dir() == cache / "zep-dev/tools/bin"
    assert tools.get_record_dir() == cache / "zep-dev/tools/records"


@pytest.mark.parametrize("command", ["yamale", "yamllint"])
def test_ct_validators_are_installed_beside_zep_dev(command: str) -> None:
    assert shutil.which(command, path=sysconfig.get_path("scripts"))
