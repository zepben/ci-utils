"""Snapshot the Developer's standalone Agents before OpenShell mounts them read-only."""

import errno
import fcntl
import os
import shutil
import stat
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from zep_dev.agent_sandboxes.config import SandboxesConfig
from zep_dev.agent_sandboxes.spec import (
    AgentName,
    SandboxHostPaths,
    agent_name,
    expand_home,
)
from zep_dev.errors import ZepDevError


@dataclass(frozen=True)
class Agent:
    """One executable file, as selected during preflight."""

    name: AgentName
    source: Path
    selected: os.stat_result

    def snapshot_into(self, directory: Path) -> None:
        try:
            with open(self.source, "rb", opener=_open_source) as source:
                self._check_source(source)
                with (directory / self.name).open("xb") as target:
                    _copy(source, target)
                    self._check_source(source)
                    os.fchmod(target.fileno(), 0o555)
        except OSError as error:
            raise ZepDevError(f"Cannot snapshot Agent {self.name}: {error}") from error

    def _check_source(self, source: BinaryIO) -> None:
        current = os.fstat(source.fileno())
        # An upgrade can replace the path or change the selected inode in place.
        if (
            not os.path.samestat(current, self.selected)
            or current.st_mode != self.selected.st_mode
            or current.st_size != self.selected.st_size
            or current.st_ctime_ns != self.selected.st_ctime_ns
        ):
            raise ZepDevError(
                f"Cannot snapshot Agent {self.name}: {self.source} changed since preflight"
            )


def select_agents(
    paths: SandboxHostPaths, config: SandboxesConfig
) -> tuple[Agent, ...]:
    agents = []
    # A symlink at sandboxes/ can put this Sandbox's directory outside the state root.
    state = paths.zep_dev_state.resolve()
    directory = paths.directory.resolve()
    for name, entry in config.agents.items():
        try:
            command = agent_name(name)
            expanded = expand_home(entry, str(config.home))
            if expanded is None:
                raise ValueError("its Host path must be absolute or start with ~/")
            source = Path(expanded).resolve(strict=True)
            if source.is_relative_to(state) or source.is_relative_to(directory):
                raise ValueError("cannot snapshot an Agent from zep-dev state")
            selected = source.lstat()
            if not stat.S_ISREG(selected.st_mode) or not os.access(
                source, os.R_OK | os.X_OK
            ):
                raise ValueError("expected a readable, executable regular file")
            agents.append(Agent(command, source, selected))
        except (OSError, RuntimeError, ValueError) as error:
            # Path.resolve raises RuntimeError for symlink loops on Python 3.12.
            raise ZepDevError(
                f"Agent {name!r} ({entry!r}) in {config.path}: {error}"
            ) from error
    return tuple(agents)


def _open_source(path: str, flags: int) -> int:
    # Preflight resolved symlinks. Don't follow a replacement or block on a FIFO.
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _copy(source: BinaryIO, target: BinaryIO) -> None:
    # Share storage where possible, never the inode: chmod and Podman's SELinux
    # relabel must affect only the snapshot, not the Host installation.
    try:
        fcntl.ioctl(target.fileno(), fcntl.FICLONE, source.fileno())
    except OSError as error:
        if error.errno not in (
            errno.EXDEV,
            errno.EOPNOTSUPP,
            errno.ENOTTY,
            errno.EINVAL,
        ):
            raise
        shutil.copyfileobj(source, target)


def snapshot_agents(agents: Sequence[Agent], directory: Path) -> None:
    try:
        directory.mkdir(mode=0o700, parents=True)
    except OSError as error:
        raise ZepDevError(
            f"Cannot create Agent directory {directory}: {error}"
        ) from error
    with ExitStack() as cleanup:
        cleanup.callback(shutil.rmtree, directory)
        for agent in agents:
            agent.snapshot_into(directory)
        cleanup.pop_all()
