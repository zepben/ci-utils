"""Select Host repositories for a Sandbox and recover commits from Clones.

Clones use Git's transport over OpenShell's SSH (gitsecurityboundary(7)). Binds instead
share writable Host directories. For Clones the Host pushes to refs/remotes/host/*
and refs/tags/* in the Sandbox repository and fetches into refs/remotes/NAME/* on the Host.
The repository selection is Host state, never read back from the Sandbox.
"""

import os
import re
import shlex
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from zep_dev.agent_sandboxes.host_files import write_private_file
from zep_dev.agent_sandboxes.spec import (
    Bind,
    RepositorySelection,
    SandboxHostPaths,
    SandboxName,
    Worktree,
    overlaps,
)
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.execution import CommandResult, execute

# OpenShell's supervisor runs an SSH exec through a login shell unless this is set; it accepts
# no other environment from the client (v0.1.12, openshell-supervisor-process/src/ssh.rs:726,
# 935–950).
SSH_OPTIONS = ("-o", "SetEnv=OPENSHELL_NO_LOGIN_SHELL=1")
# A Sandbox repository name is a directory name, a shell argument and part of a remote URL.
_REPOSITORY_NAME = re.compile(r"[A-Za-z0-9._-]+")
_HOST_PUSH = "+refs/heads/*:refs/remotes/host/*"
_TAGS = "refs/tags/*:refs/tags/*"

# $1 name, $2 user.name, $3 user.email, $4 the Host repository's origin URL or empty.
_INIT = """
mkdir -p ~/git && mkdir ~/git/"$1" &&
git init -q ~/git/"$1" &&
git -C ~/git/"$1" config user.name "$2" &&
git -C ~/git/"$1" config user.email "$3" &&
{ [ -z "$4" ] || git -C ~/git/"$1" remote add origin "$4"; }
"""
# $1 name, $2 branch. No upstream: refs/remotes/host/* changes only when the Developer pushes.
_CHECKOUT = """
git -C ~/git/"$1" switch -q --no-track -c "$2" "refs/remotes/host/$2"
"""
# Check without refreshing the index. A failed check must never look like an empty result.
_CHECK_BEFORE_DESTRUCTION = """
cd ~/git/"$1" || exit
refuse() { echo "$1" >&2; exit 1; }
git symbolic-ref -q HEAD >/dev/null || refuse "HEAD is detached or unreadable; check out a branch"
git rev-parse --verify HEAD >/dev/null || exit
changes=$(git --no-optional-locks status --porcelain --untracked-files=normal) || exit
[ -z "$changes" ] || refuse "uncommitted changes; commit them first"
stashes=$(git stash list -1 --format=%H) || exit
[ -z "$stashes" ] || refuse "outstanding stash; resolve it first"
"""


@dataclass(frozen=True)
class HostRepository:
    """A Host repository resolved and validated for cloning."""

    common_dir: Path
    """Absolute and resolved: the repository's identity, shared by all its worktrees."""
    sandbox_repository_name: str
    branch: str
    user_name: str
    user_email: str
    origin: str | None


def _ssh_prefix(paths: SandboxHostPaths) -> list[str]:
    return ["ssh", "-F", str(paths.ssh_config), *SSH_OPTIONS]


def ssh_command(
    paths: SandboxHostPaths, alias: str, script: str, *args: str
) -> list[str]:
    # ssh joins its remaining arguments with spaces, so the remote command is one quoted string.
    remote = shlex.join(["sh", "-c", script, "sh", *args])
    return [*_ssh_prefix(paths), alias, remote]


def ssh_environment(paths: SandboxHostPaths) -> dict[str, str]:
    """For zep-dev's own git push and fetch: never the Developer's ~/.ssh/config."""
    command = shlex.join(_ssh_prefix(paths))
    return os.environ | {"GIT_SSH_COMMAND": command}


def sandbox_url(alias: str, name: str) -> str:
    """upload-pack and receive-pack expand a leading ~ from the Sandbox's HOME (git path.c, interpolate_path)."""
    return f"{alias}:~/git/{name}"


def run_in_sandbox(paths: SandboxHostPaths, alias: str, script: str, *args: str) -> str:
    return execute(
        *ssh_command(paths, alias, script, *args),
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
    ).stdout


def ssh_alias(block: str) -> str:
    """The Host the block names first: OpenShell's alias for the Sandbox."""
    for line in block.splitlines():
        keyword, _, value = line.strip().partition(" ")
        if keyword.lower() == "host" and value.strip():
            return value.split()[0]
    raise RuntimeError(f"no Host line in the Sandbox's SSH config:\n{block}")


def sandbox_repository_name(common_dir: Path) -> str:
    """Named after the main worktree, whichever worktree is selected, so relative paths between
    sibling repositories such as ../energy-workbench-server hold in the Sandbox."""
    name = (
        common_dir.parent.name
        if common_dir.name == ".git"
        else common_dir.name.removesuffix(".git")
    )
    # This must name one child of ~/git, including when read back from the repository selection on the Host.
    if not _REPOSITORY_NAME.fullmatch(name) or name in {".", ".."}:
        raise ZepDevError(
            f"Repository {common_dir}: its Sandbox repository name {name!r} must be letters, digits,"
            " '.', '_' and '-'"
        )
    return name


def include_hint(home: Path, paths: SandboxHostPaths) -> str | None:
    """The line the Developer's ~/.ssh/config needs for `git fetch NAME`, if it lacks it."""
    config = home / ".ssh/config"
    if config.is_file() and "zep-dev/sandboxes/" in config.read_text():
        return None
    return (
        f"git fetch needs this line at the top of {config}, before any Host block:\n"
        f"  Include {paths.directory.parent}/*/ssh_config"
    )


@cache
def _local_git_variables() -> tuple[str, ...]:
    """Git hooks can export repository paths that override even an explicit git -C."""
    result = execute(
        "git", "rev-parse", "--local-env-vars", capture_stdout=True, skip_resolve=True
    )
    return tuple(result.stdout.splitlines())


def run_git(
    *args: str, env: dict[str, str] | None = None, capture: bool = True
) -> CommandResult:
    environment = os.environ.copy() if env is None else env.copy()
    for key in _local_git_variables():
        environment.pop(key, None)
    return execute(
        "git",
        *args,
        capture_stdout=capture,
        capture_stderr=capture,
        skip_resolve=True,
        check=False,
        env=environment,
    )


def _host_git(
    what: str, *args: str, env: dict[str, str] | None = None, capture: bool = True
) -> None:
    """A Host Git command that must succeed; uncaptured, its output and progress go to stderr."""
    result = run_git(*args, env=env, capture=capture)
    if result.returncode != 0:
        detail = result.stderr.strip() if capture else ""
        raise ZepDevError(
            f"{what} failed: {detail or f'exit status {result.returncode}'}"
        )


def git_setting(path: Path, key: str) -> str:
    value = run_git("-C", str(path), "config", key).stdout.strip()
    if not value:
        raise ZepDevError(
            f"Repository {path}: it has no {key}, which commits in the Sandbox"
            f" need; set it with: git config {key} <value>"
        )
    return value


def find_common_dir(path: Path) -> Path | None:
    """The common dir of the repository containing path; None outside one."""
    result = run_git(
        "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    return Path(result.stdout.strip()).resolve() if result.returncode == 0 else None


def working_tree(path: Path) -> tuple[Path, Path]:
    """Return the working tree root and Git common directory."""
    # --show-toplevel fails in a bare repository too.
    located = run_git(
        "-C",
        str(path),
        "rev-parse",
        "--path-format=absolute",
        "--show-toplevel",
        "--git-common-dir",
    )
    if located.returncode != 0:
        raise ZepDevError(f"Repository {path}: it is not a git working tree")
    lines = located.stdout.splitlines()
    if len(lines) != 2:
        raise ZepDevError(
            f"Repository {path}: cannot record a path containing line breaks"
        )
    root = Path(lines[0]).resolve()
    if not path.resolve().is_relative_to(root):
        raise ZepDevError(
            f"Repository {path}: outside the working tree reported by Git: {root}"
        )
    return root, Path(lines[1]).resolve()


def checked_origin(path: Path) -> str | None:
    origin = run_git("-C", str(path), "remote", "get-url", "origin")
    url = origin.stdout.strip() if origin.returncode == 0 else None
    if (
        url
        and url.lower().startswith(("http://", "https://"))
        and "@" in urlsplit(url).netloc
    ):
        raise ZepDevError(f"Repository {path}: remove credentials from its HTTP origin")
    return url


def resolve_bind(path: Path) -> Bind:
    try:
        source = path.resolve(strict=True)
    except OSError as error:
        raise ZepDevError(f"Cannot bind {path}: {error.strerror}") from error
    if not source.is_dir():
        raise ZepDevError(f"Cannot bind {path}: not a directory")
    # The VM shares a Bind at its own path; ":" separates entries of ZEP_DEV_HOST_PATH_DIRS.
    if ":" in str(source):
        raise ZepDevError(
            f"Cannot bind {source}: cannot share a path containing ':' with the VM"
        )
    return Bind(source)


def resolve(path: Path) -> HostRepository:
    """Resolve a working tree with a Git identity and a checked-out branch with a commit."""
    _, common_dir = working_tree(path)
    name = sandbox_repository_name(common_dir)
    branch = run_git("-C", str(path), "symbolic-ref", "--short", "HEAD")
    if branch.returncode != 0:
        raise ZepDevError(
            f"Repository {path}: its HEAD is detached; check out a branch first"
        )
    # An unborn branch has a name but cannot be pushed. Refuse it before provisioning.
    if run_git("-C", str(path), "rev-parse", "--verify", "HEAD").returncode != 0:
        raise ZepDevError(f"Repository {path}: the selected branch has no commit")
    return HostRepository(
        common_dir=common_dir,
        sandbox_repository_name=name,
        branch=branch.stdout.strip(),
        user_name=git_setting(path, "user.name"),
        user_email=git_setting(path, "user.email"),
        origin=checked_origin(path),
    )


def _validate_selection(
    selection: RepositorySelection, paths: SandboxHostPaths
) -> None:
    for source in selection.binds:
        _check_selection_path(source)
    _validate_repository_names(selection)
    _validate_mount_overlaps(selection, paths)


def _validate_repository_names(selection: RepositorySelection) -> None:
    names: set[str] = set()
    # A Bind is mounted at its Host path, so only Clones and Worktrees use ~/git/<name>.
    for common_dir in (
        *selection.clones,
        *(tree.common_dir for tree in selection.worktrees),
    ):
        _check_selection_path(common_dir)
        # Selecting the same Host repository twice also gives a duplicate Sandbox repository name.
        name = sandbox_repository_name(common_dir)
        if name in names:
            raise ZepDevError(
                f"Selection gives the Sandbox repository name {name} more than once"
            )
        names.add(name)


def _check_selection_path(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise ZepDevError(f"Invalid selection path: {path}")


def _validate_mount_overlaps(
    selection: RepositorySelection, paths: SandboxHostPaths
) -> None:
    # A writable mount (Bind or Worktree) must not grant write access to recovery
    # destinations or zep-dev's own state.
    # A symlink at sandboxes/ can place the operational directory outside the state root.
    protected = [
        paths.zep_dev_state.resolve(),
        paths.directory.resolve(),
        *selection.clones,
    ]
    for tree in selection.worktrees:
        if tree.sandbox != paths.directory.name or tree.common_dir.name != ".git":
            raise ZepDevError(f"Invalid Worktree in {paths.repositories}")
    writable = [*selection.binds]
    for tree in selection.worktrees:
        writable.extend((tree.directory, tree.common_dir))
    for root in writable:
        for other in protected:
            if overlaps(root, other):
                raise ZepDevError(f"Cannot share {root}: overlaps {other}")
        protected.append(root)


def _resolve_binds(paths: Sequence[Path]) -> tuple[Bind, ...]:
    """Validate every path before dropping duplicate and nested Binds."""
    by_source = {bind.source: bind for bind in map(resolve_bind, paths)}
    return tuple(
        bind
        for source, bind in by_source.items()
        if not any(parent in by_source for parent in source.parents)
    )


def resolve_selection(
    paths: SandboxHostPaths,
    clone_paths: Sequence[Path],
    bind_paths: Sequence[Path],
    worktrees: Sequence[Worktree] = (),
) -> tuple[tuple[HostRepository, ...], tuple[Bind, ...]]:
    clones = tuple(resolve(path) for path in clone_paths)
    binds = _resolve_binds(bind_paths)
    _validate_selection(_selection(clones, binds, worktrees), paths)
    return clones, binds


def _selection(
    clones: Sequence[HostRepository],
    binds: Sequence[Bind],
    worktrees: Sequence[Worktree],
) -> RepositorySelection:
    return RepositorySelection(
        clones=tuple(repo.common_dir for repo in clones),
        binds=tuple(bind.source for bind in binds),
        worktrees=tuple(worktrees),
    )


def record(
    paths: SandboxHostPaths,
    clones: Sequence[HostRepository],
    binds: Sequence[Bind],
    worktrees: Sequence[Worktree] = (),
) -> None:
    """Record every recovery destination before the first clone, including any that fail."""
    paths.directory.mkdir(parents=True, exist_ok=True)
    write_private_file(
        paths.repositories,
        _selection(clones, binds, worktrees).model_dump_json().encode(),
    )


def recorded(paths: SandboxHostPaths) -> RepositorySelection:
    """The Host's selection. A missing file is not an empty selection."""
    try:
        contents = paths.repositories.read_text()
        # Legacy records had one absolute Git common directory per line, so an empty
        # file meant no Clones. New records always contain a JSON object.
        if not contents or contents.startswith("/"):
            selection = RepositorySelection(
                clones=tuple(Path(line) for line in contents.splitlines()), binds=()
            )
        else:
            selection = RepositorySelection.model_validate_json(contents)
    except (OSError, ValueError) as error:
        # It may list Worktrees; guessing them could unlock or delete Host files.
        raise ZepDevError(
            f"Cannot read recorded repositories in {paths.repositories}: {error}."
            " Restore the file, or remove it to delete the Sandbox without cleaning up"
            " its Worktrees"
        ) from None
    _validate_selection(selection, paths)
    return selection


def _has_sandbox_remote(common_dir: Path, sandbox: SandboxName, alias: str) -> bool:
    """Return True for this Sandbox's remote, False if absent.

    Refuse a different destination to avoid overwriting another remote's tracking refs.
    """
    result = run_git(
        f"--git-dir={common_dir}", "config", "--get-all", f"remote.{sandbox}.url"
    )
    if result.returncode == 1:
        return False
    if result.returncode != 0:
        raise ZepDevError(f"Repository {common_dir}: cannot inspect remote {sandbox}")
    if result.stdout.splitlines() != [
        sandbox_url(alias, sandbox_repository_name(common_dir))
    ]:
        raise ZepDevError(
            f"Repository {common_dir}: remote {sandbox} is not this Sandbox's;"
            " rename the conflicting remote first"
        )
    return True


def _in_sandbox(
    paths: SandboxHostPaths, alias: str, what: str, script: str, *args: str
) -> None:
    try:
        run_in_sandbox(paths, alias, script, *args)
    except subprocess.CalledProcessError as error:
        message = (error.stderr or "").strip() or f"exit status {error.returncode}"
        raise ZepDevError(f"{what} failed: {message}") from None


def clone(
    paths: SandboxHostPaths, sandbox: SandboxName, repository: HostRepository
) -> None:
    """Create the Sandbox repository on the branch selected during Preflight."""
    alias = ssh_alias(paths.ssh_config.read_text())
    has_remote = _has_sandbox_remote(repository.common_dir, sandbox, alias)
    label = f"Repository {repository.common_dir}"
    git_dir = f"--git-dir={repository.common_dir}"
    _in_sandbox(
        paths,
        alias,
        f"Sandbox repository {repository.sandbox_repository_name}: initialisation",
        _INIT,
        repository.sandbox_repository_name,
        repository.user_name,
        repository.user_email,
        repository.origin or "",
    )
    if not has_remote:
        # --no-tags keeps the Agent's tags out of the Developer's repository.
        _host_git(
            f"{label}: adding remote {sandbox}",
            git_dir,
            "remote",
            "add",
            "--no-tags",
            sandbox,
            sandbox_url(alias, repository.sandbox_repository_name),
        )
    # Set remote.NAME.push so git push NAME <branch> leaves the Agent's branch alone.
    # The + allows rebased Host branches without --force: refs/remotes/host/* holds no Agent work.
    _host_git(
        f"{label}: configuring remote {sandbox}",
        git_dir,
        "config",
        f"remote.{sandbox}.push",
        _HOST_PUSH,
    )
    _host_git(
        f"{label}: git push {sandbox} {repository.branch}",
        git_dir,
        "push",
        sandbox,
        repository.branch,
        env=ssh_environment(paths),
        capture=False,
    )
    # Tags too: zep-dev's chart version is git describe --tags. Captured, as a repository's
    # tags would print a line each.
    _host_git(
        f"{label}: pushing its tags",
        git_dir,
        "push",
        sandbox,
        _TAGS,
        env=ssh_environment(paths),
    )
    _in_sandbox(
        paths,
        alias,
        f"Sandbox repository {repository.sandbox_repository_name}: checking out {repository.branch}",
        _CHECKOUT,
        repository.sandbox_repository_name,
        repository.branch,
    )


def check_before_destruction(
    paths: SandboxHostPaths, sandbox: SandboxName, common_dir: Path
) -> None:
    """Verify the Host fetch destination and check the Sandbox repository for unfinished work."""
    if not common_dir.is_dir():
        raise ZepDevError(f"Repository {common_dir}: Host repository no longer exists")
    alias = ssh_alias(paths.ssh_config.read_text())
    _has_sandbox_remote(common_dir, sandbox, alias)
    name = sandbox_repository_name(common_dir)
    _in_sandbox(
        paths,
        alias,
        f"Sandbox repository {name}: checking for unfinished work",
        _CHECK_BEFORE_DESTRUCTION,
        name,
    )


def fetch_branches(
    paths: SandboxHostPaths, sandbox: SandboxName, common_dir: Path
) -> None:
    """Fetch every branch without relying on the Developer's named remote or its refspecs."""
    alias = ssh_alias(paths.ssh_config.read_text())
    _host_git(
        f"Repository {common_dir}: git fetch {sandbox}",
        f"--git-dir={common_dir}",
        "fetch",
        "--atomic",
        "--no-tags",
        "--no-prune",
        "--no-write-fetch-head",
        "--no-recurse-submodules",
        sandbox_url(alias, sandbox_repository_name(common_dir)),
        f"+refs/heads/*:refs/remotes/{sandbox}/*",
        env=ssh_environment(paths),
        capture=False,
    )
