"""Repositories linked into a Sandbox: the Developer's git on the host, and the Sandbox's own copy.

Content crosses only through git's transport, over OpenShell's SSH (gitsecurityboundary(7)): the
host's git never runs in a repository the Sandbox can write. The host's push writes only the
copy's refs/remotes/host/* and refs/tags/*; its fetch writes only refs/remotes/NAME/*. The list
of linked repositories is host state, never read back from the Sandbox.
"""

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from zep_dev.agent_sandboxes.spec import SandboxName, SandboxPaths
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.execution import CommandResult, execute

# OpenShell's supervisor runs an SSH exec through a login shell unless this is set; it accepts
# no other environment from the client (v0.1.12, openshell-supervisor-process/src/ssh.rs:726,
# 935–950).
SSH_OPTIONS = ("-o", "SetEnv=OPENSHELL_NO_LOGIN_SHELL=1")
# A Sandbox name is a directory name, a shell argument and part of a remote URL.
_REPOSITORY_NAME = re.compile(r"[A-Za-z0-9._-]+")
_HOST_PUSH = "+refs/heads/*:refs/remotes/host/*"
_TAGS = "refs/tags/*:refs/tags/*"

# $1 name, $2 user.name, $3 user.email, $4 the host's origin URL or empty. Every step can be rerun.
_INIT = """
git init -q ~/git/"$1" &&
git -C ~/git/"$1" config user.name "$2" &&
git -C ~/git/"$1" config user.email "$3" &&
{ [ -z "$4" ] || git -C ~/git/"$1" remote get-url origin >/dev/null 2>&1 || git -C ~/git/"$1" remote add origin "$4"; }
"""
# $1 name, $2 branch. No upstream: refs/remotes/host/* changes only when the Developer pushes.
_CHECKOUT = """
cd ~/git/"$1" &&
if git show-ref -q --verify "refs/heads/$2"; then git switch -q "$2"
else git switch -q --no-track -c "$2" "refs/remotes/host/$2"; fi
"""
# $1 name. --no-verify: no hook the Agent installed runs.
_SNAPSHOT = """
cd ~/git/"$1" || exit
[ -z "$(git status --porcelain)" ] ||
  { git switch -q -c zep-dev/uncommitted && git add -A && git commit -q --no-verify -m "Uncommitted at unlink"; }
"""
# $1 name.
_DELETE = """
rm -rf ~/git/"$1"
"""


@dataclass(frozen=True)
class HostRepository:
    """A Developer's repository that passed the host-side checks of link."""

    common_dir: Path
    """Absolute and resolved: the repository's identity, shared by all its worktrees."""
    name: str
    """Its Sandbox name."""
    branch: str
    user_name: str
    user_email: str
    origin: str | None


def ssh_command(paths: SandboxPaths, alias: str, script: str, *args: str) -> list[str]:
    # ssh joins its remaining arguments with spaces, so the remote command is one quoted string.
    remote = shlex.join(["sh", "-c", script, "sh", *args])
    return ["ssh", "-F", str(paths.ssh_config), *SSH_OPTIONS, alias, remote]


def ssh_environment(paths: SandboxPaths) -> dict[str, str]:
    """For zep-dev's own git push and fetch: never the Developer's ~/.ssh/config."""
    command = shlex.join(["ssh", "-F", str(paths.ssh_config), *SSH_OPTIONS])
    return os.environ | {"GIT_SSH_COMMAND": command}


def sandbox_url(alias: str, name: str) -> str:
    """upload-pack and receive-pack expand a leading ~ from the Sandbox's HOME (git path.c, interpolate_path)."""
    return f"{alias}:~/git/{name}"


def run_in_sandbox(paths: SandboxPaths, alias: str, script: str, *args: str) -> str:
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


def repository_name(common_dir: Path) -> str:
    """Named after the main worktree, whichever worktree is linked, so relative paths between
    sibling repositories such as ../energy-workbench-server hold in the Sandbox."""
    if common_dir.name == ".git":
        return common_dir.parent.name
    return common_dir.name.removesuffix(".git")


def include_hint(home: Path, paths: SandboxPaths) -> str | None:
    """The line the Developer's ~/.ssh/config needs for `git fetch NAME`, if it lacks it."""
    config = home / ".ssh/config"
    if config.is_file() and "zep-dev/sandboxes/" in config.read_text():
        return None
    return (
        f"git fetch needs this line at the top of {config}, before any Host block:\n"
        f"  Include {paths.directory.parent}/*/ssh_config"
    )


def _git(*args: str) -> CommandResult:
    return execute(
        "git",
        *args,
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
        check=False,
    )


def _host_git(
    what: str, *args: str, env: dict[str, str] | None = None, capture: bool = True
) -> None:
    """A host git command that must succeed; uncaptured, its output and progress go to stderr."""
    result = execute(
        "git",
        *args,
        capture_stdout=capture,
        capture_stderr=capture,
        skip_resolve=True,
        check=False,
        env=env,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() if capture else ""
        raise ZepDevError(
            f"{what} failed: {detail or f'exit status {result.returncode}'}"
        )


def _setting(path: Path, key: str) -> str:
    value = _git("-C", str(path), "config", key).stdout.strip()
    if not value:
        raise ZepDevError(
            f"Repository {path}: it has no {key}, which commits in the Sandbox"
            f" need; set it with: git config {key} <value>"
        )
    return value


def find_common_dir(path: Path) -> Path | None:
    """The common dir of the repository containing path; None outside one."""
    result = _git(
        "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    return Path(result.stdout.strip()).resolve() if result.returncode == 0 else None


def resolve(path: Path) -> HostRepository:
    """The repository containing path, if link can push it: a working tree on a branch, with an identity."""
    # --show-toplevel fails in a bare repository too.
    located = _git(
        "-C",
        str(path),
        "rev-parse",
        "--path-format=absolute",
        "--show-toplevel",
        "--git-common-dir",
    )
    if located.returncode != 0:
        raise ZepDevError(f"Repository {path}: it is not a git working tree")
    common_dir = Path(located.stdout.splitlines()[1]).resolve()
    name = repository_name(common_dir)
    # The regex allows . and .., and the unlink script's rm -rf ~/git/".." would delete HOME.
    if not _REPOSITORY_NAME.fullmatch(name) or name in {".", ".."}:
        raise ZepDevError(
            f"Repository {path}: its Sandbox name {name!r} must be letters, digits,"
            " '.', '_' and '-'"
        )
    branch = _git("-C", str(path), "symbolic-ref", "--short", "HEAD")
    if branch.returncode != 0:
        raise ZepDevError(
            f"Repository {path}: its HEAD is detached; check out a branch first"
        )
    origin = _git("-C", str(path), "remote", "get-url", "origin")
    return HostRepository(
        common_dir=common_dir,
        name=name,
        branch=branch.stdout.strip(),
        user_name=_setting(path, "user.name"),
        user_email=_setting(path, "user.email"),
        origin=origin.stdout.strip() if origin.returncode == 0 else None,
    )


def listed(paths: SandboxPaths) -> list[Path]:
    """The linked repositories' common dirs; a missing file is empty."""
    if not paths.repositories.exists():
        return []
    return [Path(line) for line in paths.repositories.read_text().splitlines() if line]


def _write_listed(paths: SandboxPaths, common_dirs: list[Path]) -> None:
    paths.repositories.write_text("".join(f"{path}\n" for path in common_dirs))


def _remote_url(common_dir: Path, sandbox: SandboxName) -> str | None:
    result = _git(f"--git-dir={common_dir}", "config", "--get", f"remote.{sandbox}.url")
    return result.stdout.strip() if result.returncode == 0 else None


def has_remote(common_dir: Path, sandbox: SandboxName) -> bool:
    return _remote_url(common_dir, sandbox) is not None


def _check_linkable(
    paths: SandboxPaths, sandbox: SandboxName, alias: str, repository: HostRepository
) -> None:
    linked = listed(paths)
    if repository.common_dir in linked:
        raise ZepDevError(
            f"Repository {repository.common_dir}: it is linked to Sandbox {sandbox};"
            f" push more with: git push {sandbox} <branch>"
        )
    for other in linked:
        if repository_name(other) == repository.name:
            raise ZepDevError(
                f"Repository {repository.common_dir}: its Sandbox name {repository.name}"
                f" is taken in Sandbox {sandbox} by {other}"
            )
    url = _remote_url(repository.common_dir, sandbox)
    if url is not None and url != sandbox_url(alias, repository.name):
        raise ZepDevError(
            f"Repository {repository.common_dir}: remote {sandbox} is not this Sandbox's"
            f" ({url}); choose another Sandbox name"
        )


def _in_sandbox(
    paths: SandboxPaths, alias: str, what: str, script: str, *args: str
) -> None:
    try:
        run_in_sandbox(paths, alias, script, *args)
    except subprocess.CalledProcessError as error:
        message = (error.stderr or "").strip() or f"exit status {error.returncode}"
        raise ZepDevError(f"{what} in the Sandbox failed: {message}") from None


def link(paths: SandboxPaths, sandbox: SandboxName, repository: HostRepository) -> None:
    """Give the Sandbox its own copy of the repository, on the Developer's branch.

    Every step can be rerun, so a link that failed partway is finished by running it again;
    the repository is listed last.
    """
    alias = ssh_alias(paths.ssh_config.read_text())
    _check_linkable(paths, sandbox, alias, repository)
    label = f"Repository {repository.common_dir}"
    git_dir = f"--git-dir={repository.common_dir}"
    _in_sandbox(
        paths,
        alias,
        f"{label}: creating its copy",
        _INIT,
        repository.name,
        repository.user_name,
        repository.user_email,
        repository.origin or "",
    )
    if _remote_url(repository.common_dir, sandbox) is None:
        # --no-tags keeps the Agent's tags out of the Developer's repository.
        _host_git(
            f"{label}: adding remote {sandbox}",
            git_dir,
            "remote",
            "add",
            "--no-tags",
            sandbox,
            sandbox_url(alias, repository.name),
        )
    # Without it, git push NAME <branch> would write the branch the Agent works on. Its + lets a
    # branch rebased on the host push without --force; refs/remotes/host/* holds no Agent work.
    _host_git(
        f"{label}: configuring remote {sandbox}",
        git_dir,
        "config",
        f"remote.{sandbox}.push",
        _HOST_PUSH,
    )
    # Tags too: zep-dev's chart version is git describe --tags.
    _host_git(
        f"{label}: git push {sandbox} {repository.branch}",
        git_dir,
        "push",
        sandbox,
        repository.branch,
        _TAGS,
        env=ssh_environment(paths),
        capture=False,
    )
    _in_sandbox(
        paths,
        alias,
        f"{label}: checking out {repository.branch}",
        _CHECKOUT,
        repository.name,
        repository.branch,
    )
    _write_listed(paths, [*listed(paths), repository.common_dir])


def unlink(paths: SandboxPaths, sandbox: SandboxName, common_dir: Path) -> None:
    """Fetch everything the Sandbox's copy holds, uncommitted work included, then delete the copy.

    A failure stops before anything is removed. The host's remote and its fetched branches stay.
    """
    if common_dir not in listed(paths):
        raise ZepDevError(
            f"Repository {common_dir}: it is not linked to Sandbox {sandbox}"
        )
    alias = ssh_alias(paths.ssh_config.read_text())
    name = repository_name(common_dir)
    label = f"Repository {common_dir}"
    _in_sandbox(paths, alias, f"{label}: committing uncommitted work", _SNAPSHOT, name)
    _host_git(
        f"{label}: git fetch {sandbox}",
        f"--git-dir={common_dir}",
        "fetch",
        sandbox,
        env=ssh_environment(paths),
        capture=False,
    )
    _in_sandbox(paths, alias, f"{label}: deleting its copy", _DELETE, name)
    _write_listed(paths, [path for path in listed(paths) if path != common_dir])
