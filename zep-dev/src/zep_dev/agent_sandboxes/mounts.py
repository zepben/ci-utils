"""Mounts: Host files and directories mounted read-only in a Sandbox.

Standard Mounts come from the Developer's sandboxes.yaml, read from the Host only, never
from the current directory or a repository: an Agent can write to Binds and Clones, so a
file there could widen the next Sandbox's Mounts. Ad-hoc Mounts come from
`sandbox create --mount` and are added to them.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from zep_dev.agent_sandboxes.spec import (
    Mount,
    SandboxHostPaths,
    check_mount_targets,
    overlaps,
    parse_mount,
    sandboxes_config_path,
)
from zep_dev.errors import ZepDevError


class SandboxesConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mounts: tuple[str, ...] = ()


def select_mounts(
    paths: SandboxHostPaths,
    environ: Mapping[str, str],
    ad_hoc: Sequence[str],
    cwd: Path,
) -> tuple[Mount, ...]:
    """The standard Mounts, then the ad-hoc ones, each with its Host path's symlinks followed."""
    host_home = Path(environ["HOME"])
    path = sandboxes_config_path(environ)
    mounts = [
        _parse(entry, host_home, None, f"Mount {entry!r} in {path}")
        for entry in _standard_entries(path)
    ]
    mounts += [_parse(entry, host_home, cwd, f"--mount {entry!r}") for entry in ad_hoc]
    check_mount_targets(mounts)
    state = paths.zep_dev_state.resolve()
    return tuple(_resolve(mount, state) for mount in mounts)


def _standard_entries(path: Path) -> tuple[str, ...]:
    if not path.exists():
        return ()
    try:
        document = yaml.safe_load(path.read_text())
        return SandboxesConfig.model_validate(document or {}).mounts
    except (OSError, yaml.YAMLError, ValidationError) as error:
        raise ZepDevError(f"Cannot read {path}: {error}") from error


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
