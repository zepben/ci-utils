"""Links between Host repositories and Sandbox repositories.

Content crosses only through Git's transport, over OpenShell's SSH (gitsecurityboundary(7)):
Host Git never runs in a repository the Sandbox can write. The Host pushes to refs/remotes/host/*
and refs/tags/* in the Sandbox repository and fetches into refs/remotes/NAME/* on the Host.
The list of linked repositories is Host state, never read back from the Sandbox.
"""

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from zep_dev.agent_sandboxes.host_files import write_private_file
from zep_dev.agent_sandboxes.spec import SandboxHostPaths, SandboxName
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

# $1 name, $2 user.name, $3 user.email, $4 the Host repository's origin URL or empty. Every step can be rerun.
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
# Check without refreshing the index. A failed check must never look like an empty result.
_CHECK_BEFORE_REMOVAL = """
cd ~/git/"$1" || exit
refuse() { echo "$1" >&2; exit 1; }
git symbolic-ref -q HEAD >/dev/null || refuse "HEAD is detached or unreadable; check out a branch"
git rev-parse --verify HEAD >/dev/null || exit
changes=$(git --no-optional-locks status --porcelain --untracked-files=normal) || exit
[ -z "$changes" ] || refuse "uncommitted changes; commit them first"
stashes=$(git stash list -1 --format=%H) || exit
[ -z "$stashes" ] || refuse "outstanding stash; resolve it first"
"""
# $1 name.
_DELETE = """
rm -rf ~/git/"$1"
"""


@dataclass(frozen=True)
class HostRepository:
    """A Host repository resolved and validated for linking."""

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
    """Named after the main worktree, whichever worktree is linked, so relative paths between
    sibling repositories such as ../energy-workbench-server hold in the Sandbox."""
    name = (
        common_dir.parent.name
        if common_dir.name == ".git"
        else common_dir.name.removesuffix(".git")
    )
    # This must name one child of ~/git, including when read back from the list of Links on the Host.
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


def _git(
    *args: str, env: dict[str, str] | None = None, capture: bool = True
) -> CommandResult:
    return execute(
        "git",
        *args,
        capture_stdout=capture,
        capture_stderr=capture,
        skip_resolve=True,
        check=False,
        env=env,
    )


def _host_git(
    what: str, *args: str, env: dict[str, str] | None = None, capture: bool = True
) -> None:
    """A Host Git command that must succeed; uncaptured, its output and progress go to stderr."""
    result = _git(*args, env=env, capture=capture)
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
    lines = located.stdout.splitlines()
    if len(lines) != 2:
        raise ZepDevError(
            f"Repository {path}: cannot record a path containing line breaks"
        )
    common_dir = Path(lines[1]).resolve()
    name = sandbox_repository_name(common_dir)
    branch = _git("-C", str(path), "symbolic-ref", "--short", "HEAD")
    if branch.returncode != 0:
        raise ZepDevError(
            f"Repository {path}: its HEAD is detached; check out a branch first"
        )
    origin = _git("-C", str(path), "remote", "get-url", "origin")
    url = origin.stdout.strip() if origin.returncode == 0 else None
    if (
        url
        and url.lower().startswith(("http://", "https://"))
        and "@" in urlsplit(url).netloc
    ):
        raise ZepDevError(
            f"Repository {path}: remove credentials from its HTTP origin before linking"
        )
    return HostRepository(
        common_dir=common_dir,
        sandbox_repository_name=name,
        branch=branch.stdout.strip(),
        user_name=_setting(path, "user.name"),
        user_email=_setting(path, "user.email"),
        origin=url,
    )


def initialise(paths: SandboxHostPaths) -> None:
    paths.directory.mkdir(parents=True)
    _write_links(paths, [])


def linked(paths: SandboxHostPaths) -> list[Path]:
    """Return the common directories of linked Host repositories. A missing file is not an empty list."""
    try:
        contents = paths.repositories.read_text()
    except OSError as error:
        raise ZepDevError(f"Cannot read linked repositories: {error}") from None
    common_dirs = [Path(line) for line in contents.splitlines()]
    if any(not path.is_absolute() or ".." in path.parts for path in common_dirs):
        raise ZepDevError(f"Invalid linked repository path in {paths.repositories}")
    if len({sandbox_repository_name(path) for path in common_dirs}) != len(common_dirs):
        raise ZepDevError(f"Duplicate Sandbox repository name in {paths.repositories}")
    return common_dirs


def _write_links(paths: SandboxHostPaths, common_dirs: list[Path]) -> None:
    write_private_file(
        paths.repositories, "".join(f"{path}\n" for path in common_dirs).encode()
    )


def _has_sandbox_remote(common_dir: Path, sandbox: SandboxName, alias: str) -> bool:
    """Return True for this Sandbox's remote, False if absent.

    Refuse a different destination to avoid overwriting another remote's tracking refs.
    """
    result = _git(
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


def _check_linkable(
    linked: list[Path], sandbox: SandboxName, repository: HostRepository
) -> None:
    if repository.common_dir in linked:
        raise ZepDevError(
            f"Repository {repository.common_dir}: it is linked to Sandbox {sandbox};"
            f" push more with: git push {sandbox} <branch>"
        )
    name = repository.sandbox_repository_name
    for other in linked:
        if sandbox_repository_name(other) == name:
            raise ZepDevError(
                f"Cannot link {repository.common_dir} to Sandbox {sandbox}: "
                f"Sandbox repository name {name} is taken by {other}"
            )


def _in_sandbox(
    paths: SandboxHostPaths, alias: str, what: str, script: str, *args: str
) -> None:
    try:
        run_in_sandbox(paths, alias, script, *args)
    except subprocess.CalledProcessError as error:
        message = (error.stderr or "").strip() or f"exit status {error.returncode}"
        raise ZepDevError(f"{what} failed: {message}") from None


def link(
    paths: SandboxHostPaths, sandbox: SandboxName, repository: HostRepository
) -> None:
    """Create the Sandbox repository on the Developer's branch.

    Every step can be rerun, so a link that failed partway is finished by running it again;
    record the Link last.
    """
    alias = ssh_alias(paths.ssh_config.read_text())
    common_dirs = linked(paths)
    _check_linkable(common_dirs, sandbox, repository)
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
    _write_links(paths, [*common_dirs, repository.common_dir])


def check_before_removal(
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
        _CHECK_BEFORE_REMOVAL,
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


def remove_sandbox_repository(paths: SandboxHostPaths, common_dir: Path) -> None:
    """Delete the Sandbox repository and remove its Link."""
    common_dirs = linked(paths)
    common_dirs.remove(common_dir)
    alias = ssh_alias(paths.ssh_config.read_text())
    name = sandbox_repository_name(common_dir)
    _in_sandbox(paths, alias, f"Sandbox repository {name}: deletion", _DELETE, name)
    _write_links(paths, common_dirs)
