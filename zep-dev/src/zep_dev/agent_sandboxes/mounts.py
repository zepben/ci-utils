"""Mounts: Host files and directories mounted read-only in a Sandbox.

Ad-hoc Mounts from `sandbox create --mount` are added to the standard Mounts.
"""

from collections.abc import Sequence
from pathlib import Path

from zep_dev.agent_sandboxes.config import SandboxesConfig
from zep_dev.agent_sandboxes.spec import (
    Mount,
    SandboxHostPaths,
    check_mount_targets,
    overlaps,
    parse_mount,
)
from zep_dev.errors import ZepDevError


def select_mounts(
    paths: SandboxHostPaths,
    config: SandboxesConfig,
    ad_hoc: Sequence[str],
    cwd: Path,
) -> tuple[Mount, ...]:
    """The standard Mounts, then the ad-hoc ones, each with its Host path's symlinks followed."""
    mounts = [
        _parse(entry, config.home, None, f"Mount {entry!r} in {config.path}")
        for entry in config.mounts
    ]
    mounts += [
        _parse(entry, config.home, cwd, f"--mount {entry!r}") for entry in ad_hoc
    ]
    check_mount_targets(mounts)
    state = paths.zep_dev_state.resolve()
    return tuple(_resolve(mount, state) for mount in mounts)


def _parse(entry: str, host_home: Path, cwd: Path | None, origin: str) -> Mount:
    try:
        return parse_mount(entry, host_home, cwd)
    except ValueError as error:
        raise ZepDevError(f"{origin}: {error}") from error


def _resolve(mount: Mount, state: Path) -> Mount:
    """Follow symlinks: Podman relabels a symlinked Host path's link, not its target, so the
    Sandbox could not read it (spike H1). Refuse zep-dev's state: it holds the OpenShell
    gateway's TLS material and each Sandbox's SSH config.
    """
    try:
        source = mount.source.resolve(strict=True)
    except OSError as error:
        raise ZepDevError(f"Cannot mount {mount.source}: {error.strerror}") from error
    if overlaps(source, state):
        raise ZepDevError(f"Cannot mount {mount.source}: overlaps {state}")
    return Mount(source, mount.target)
