"""Checkouts: the Developer's Git working trees, mounted into a Sandbox at the same path.

The host's Podman resolves the mount, so a Checkout must be the same directory on the host.
zep-dev cannot check that (in dev-env only some paths are), and Podman fails on a path the host
lacks.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import NewType

from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.execution import execute

Checkout = NewType("Checkout", Path)


def resolve(paths: Sequence[Path], *, cwd: Path) -> tuple[Checkout, ...]:
    """Each path as a Checkout; with none given, the working tree containing cwd."""
    checkouts = tuple(_checkout(path) for path in paths or (_toplevel(cwd),))
    repeated = {c for c in checkouts if checkouts.count(c) > 1}
    if repeated:
        raise ZepDevError(f"Checkout {min(repeated)} is given more than once")
    return checkouts


def _checkout(path: Path) -> Checkout:
    resolved = path.resolve()
    if not resolved.is_dir():
        raise ZepDevError(f"Checkout {path} is not a directory")
    # A linked worktree's .git is a file pointing into another repository's .git,
    # which would have to be mounted too; that is not supported (spike E4).
    if not (resolved / ".git").is_dir():
        raise ZepDevError(
            f"Checkout {resolved} must be the top of a Git working tree with a .git"
            " directory"
        )
    return Checkout(resolved)


def _toplevel(cwd: Path) -> Path:
    result = execute(
        "git",
        "-C",
        str(cwd),
        "rev-parse",
        "--show-toplevel",
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
        check=False,
    )
    if result.returncode != 0:
        raise ZepDevError(f"{cwd} is not in a Git working tree; pass --checkout")
    return Path(result.stdout.strip())
