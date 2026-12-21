import errno
import fcntl
import os
from pathlib import Path

import pytest

from zep_dev.agent_sandboxes.agents import select_agents, snapshot_agents
from zep_dev.agent_sandboxes.config import SandboxesConfig
from zep_dev.agent_sandboxes.spec import sandbox_host_paths, sandbox_name
from zep_dev.errors import ZepDevError


def config(home: Path, **agents: str) -> SandboxesConfig:
    return SandboxesConfig(home / "sandboxes.yaml", home, agents, ())


def test_a_versioned_host_agent_keeps_its_configured_name_and_bytes_after_an_upgrade(
    isolated_home: Path,
) -> None:
    paths = sandbox_host_paths(os.environ, sandbox_name("test"))
    version = isolated_home / "1.0"
    version.write_bytes(b"original")
    version.chmod(0o750)
    link = isolated_home / "current"
    link.symlink_to(version)
    agents = select_agents(paths, config(isolated_home, client="~/current"))
    assert agents[0].source == version
    snapshot_agents(agents, paths.agents)
    [snapshot] = paths.agents.iterdir()
    assert snapshot.name == "client"
    assert not snapshot.is_symlink() and not snapshot.samefile(version)
    assert snapshot.stat().st_mode & 0o7777 == 0o555
    assert version.stat().st_mode & 0o7777 == 0o750
    version.write_bytes(b"replacement")
    version.unlink()
    assert snapshot.read_bytes() == b"original"


@pytest.mark.parametrize(
    "entry",
    ["relative", "~/directory", "~/not-executable", "~/broken", "~/link-to-state"],
)
def test_an_agent_must_be_a_host_executable_outside_zep_dev_state(
    isolated_home: Path, entry: str
) -> None:
    paths = sandbox_host_paths(os.environ, sandbox_name("test"))
    (isolated_home / "directory").mkdir()
    (isolated_home / "not-executable").touch()
    (isolated_home / "broken").symlink_to("missing")
    paths.zep_dev_state.mkdir(parents=True)
    executable = paths.zep_dev_state / "private"
    executable.touch(mode=0o755)
    (isolated_home / "link-to-state").symlink_to(executable)
    with pytest.raises(ZepDevError, match="Agent 'client'.*sandboxes.yaml"):
        select_agents(paths, config(isolated_home, client=entry))


@pytest.mark.parametrize(
    "change", ["removed", "replaced", "symlink", "permissions", "contents"]
)
def test_a_changed_second_agent_is_refused_and_neither_snapshot_survives(
    isolated_home: Path, change: str
) -> None:
    paths = sandbox_host_paths(os.environ, sandbox_name("test"))
    first, second = isolated_home / "first", isolated_home / "second"
    for source in (first, second):
        source.write_bytes(b"original")
        source.chmod(0o755)
    agents = select_agents(
        paths, config(isolated_home, first="~/first", second="~/second")
    )
    if change == "removed":
        second.unlink()
    elif change == "replaced":
        replacement = isolated_home / "new"
        replacement.touch(mode=0o755)
        replacement.replace(second)
    elif change == "symlink":
        second.unlink()
        second.symlink_to(first)
    elif change == "permissions":
        second.chmod(0o600)
    else:
        second.write_bytes(b"changed in place")

    with pytest.raises(ZepDevError, match="Cannot snapshot Agent second"):
        snapshot_agents(agents, paths.agents)
    assert not paths.agents.exists()
    assert first.read_bytes() == b"original"


def test_a_symlinked_sandboxes_directory_does_not_make_operational_state_an_agent_source(
    isolated_home: Path,
) -> None:
    paths = sandbox_host_paths(os.environ, sandbox_name("test"))
    paths.zep_dev_state.mkdir(parents=True)
    paths.directory.parent.symlink_to(isolated_home)
    paths.directory.mkdir()
    (paths.directory / "client").touch(mode=0o755)
    with pytest.raises(ZepDevError, match="zep-dev state"):
        select_agents(paths, config(isolated_home, client="~/test/client"))


@pytest.mark.parametrize("failure", [errno.EXDEV, errno.EOPNOTSUPP, errno.EIO])
def test_only_unsupported_reflinks_fall_back_to_a_regular_copy(
    failure: int, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = sandbox_host_paths(os.environ, sandbox_name("test"))
    source = isolated_home / "client"
    source.write_bytes(b"standalone")
    source.chmod(0o755)
    agents = select_agents(paths, config(isolated_home, client=str(source)))

    def refuse_clone(target_fd: int, request: int, source_fd: int) -> None:
        assert request == fcntl.FICLONE
        raise OSError(failure, os.strerror(failure))

    monkeypatch.setattr(fcntl, "ioctl", refuse_clone)
    if failure == errno.EIO:
        with pytest.raises(ZepDevError, match="Cannot snapshot Agent client"):
            snapshot_agents(agents, paths.agents)
        assert not paths.agents.exists()
    else:
        snapshot_agents(agents, paths.agents)
        assert (paths.agents / "client").read_bytes() == b"standalone"


def test_snapshot_failure_never_deletes_an_existing_directory(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.touch()
    with pytest.raises(ZepDevError, match="Cannot create Agent directory"):
        snapshot_agents((), tmp_path)
    assert existing.exists()
