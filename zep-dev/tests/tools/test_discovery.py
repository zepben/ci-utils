import shutil
import sys
import sysconfig
from pathlib import Path

import pytest

from zep_dev.errors import ZepDevError
from zep_dev.infrastructure import tools


@pytest.fixture
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tools.get_bin_dir()
    d.mkdir(parents=True)
    tools.get_record_dir().mkdir()
    monkeypatch.setenv("PATH", f"{d}:{tmp_path}")
    return d


def install_fake(tool: tools.RequiredTool, bin_dir: Path) -> None:
    executable = bin_dir / tool.name
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    tool.write_record(tools.get_record_dir())


def test_resolve_missing(bin_dir: Path) -> None:
    with pytest.raises(ZepDevError, match="not installed"):
        tools.resolve("kind")


def test_resolve_not_executable(bin_dir: Path) -> None:
    (bin_dir / "kind").write_text("data")
    with pytest.raises(ZepDevError, match="not installed"):
        tools.resolve("kind")


def test_resolve_unknown(bin_dir: Path) -> None:
    with pytest.raises(Exception, match="Failed to locate tool"):
        tools.resolve("nosuch")


def test_resolve_accepts_the_tool_this_zep_dev_pins(bin_dir: Path) -> None:
    install_fake(tools.TOOLS_BY_NAME["kind"], bin_dir)

    tools.resolve("kind")


def test_resolve_refuses_a_tool_installed_from_another_manifest(bin_dir: Path) -> None:
    pinned = tools.TOOLS_BY_NAME["kind"]
    install_fake(pinned.model_copy(update={"version": "v0.0.1"}), bin_dir)

    with pytest.raises(
        ZepDevError, match=f"not the kind {pinned.version} this zep-dev pins"
    ):
        tools.resolve("kind")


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
