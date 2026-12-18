from pathlib import Path

import pytest
from click.shell_completion import ShellComplete

from zep_dev.cli import cli


def complete(command: str, prefix: str = "") -> list[str]:
    shell = ShellComplete(cli, {}, "zep-dev", "_ZEP_DEV_COMPLETE")
    return [item.value for item in shell.get_completions(command.split(), prefix)]


@pytest.mark.parametrize(
    ("command", "directory"),
    [
        ("sandbox shell", "sandboxes"),
        ("environment describe", "environments"),
        ("images list --environment", "environments"),
    ],
)
def test_completion_suggests_only_matching_local_names(
    command: str, directory: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert complete(command) == []

    root = tmp_path / "zep-dev" / directory
    for name in ("hcs-tests", "ewb", "hcs-auth", "hc_invalid"):
        (root / name).mkdir(parents=True)
    (root / "hc-file").touch()
    (root / "hc-link").symlink_to(root / "ewb")

    assert complete(command, "hc") == ["hcs-auth", "hcs-tests"]


def test_sandbox_create_does_not_suggest_existing_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    (tmp_path / "zep-dev/sandboxes/hcs-auth").mkdir(parents=True)
    assert complete("sandbox create") == []
