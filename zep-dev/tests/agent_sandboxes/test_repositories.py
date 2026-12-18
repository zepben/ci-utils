import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.git import git, init_repository, refs
from tests.support.openshell import ALIAS, SANDBOX, sandbox_environment
from tests.support.replace import replace
from zep_dev.agent_sandboxes import repositories
from zep_dev.agent_sandboxes.repositories import HostRepository
from zep_dev.agent_sandboxes.spec import SandboxPaths
from zep_dev.errors import ZepDevError

# The real function, for replace(): the sandbox_home fixture installs a fake under its name.
RUN_IN_SANDBOX = repositories.run_in_sandbox
PATHS = SandboxPaths(Path("/state/zep-dev/sandboxes/hcs-auth"))


def link(paths: SandboxPaths, path: Path) -> HostRepository:
    repository = repositories.resolve(path)
    repositories.link(paths, SANDBOX, repository)
    return repository


def copy(sandbox_home: Path) -> Path:
    return sandbox_home / "git" / "hosting-capacity-service"


def in_sandbox(sandbox_home: Path, *args: str) -> str:
    """Git in the Sandbox's copy, run as the Agent would."""
    return subprocess.run(
        ["git", *args],
        cwd=copy(sandbox_home),
        env=sandbox_environment(sandbox_home),
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def agent_commits(sandbox_home: Path, message: str) -> str:
    (copy(sandbox_home) / f"{message}.txt").write_text(message)
    in_sandbox(sandbox_home, "add", "-A")
    in_sandbox(sandbox_home, "commit", "-q", "-m", message)
    return in_sandbox(sandbox_home, "rev-parse", "HEAD")


# pure


def test_the_ssh_alias_is_the_first_host_line_of_ssh_config() -> None:
    block = (
        f"Host {ALIAS}\n    User sandbox\n    ProxyCommand openshell ssh-proxy\n"
        "Host openshell-other.default\n"
    )
    assert repositories.ssh_alias(block) == ALIAS


@pytest.mark.parametrize(
    ("common_dir", "name"),
    [
        ("/home/u/git/hcs/.git", "hcs"),
        ("/srv/hcs.git", "hcs"),
        ("/srv/hcs", "hcs"),
    ],
    ids=["dot-git", "bare-suffix", "no-suffix"],
)
def test_a_repositorys_sandbox_name_comes_from_its_common_dir(
    common_dir: str, name: str
) -> None:
    assert repositories.repository_name(Path(common_dir)) == name


@pytest.mark.parametrize(
    "script_args", [(), ("hcs",), ("with space", 'it\'s "quoted"', "$HOME")]
)
def test_ssh_command_names_the_ssh_config_and_its_remote_command_splits_back_exactly(
    script_args: tuple[str, ...],
) -> None:
    script = 'cd ~/git/"$1" && echo "$2"\n'

    command = repositories.ssh_command(PATHS, ALIAS, script, *script_args)

    assert command[:6] == [
        "ssh",
        "-F",
        str(PATHS.ssh_config),
        "-o",
        "SetEnv=OPENSHELL_NO_LOGIN_SHELL=1",
        ALIAS,
    ]
    [remote] = command[6:]
    assert shlex.split(remote) == ["sh", "-c", script, "sh", *script_args]


def test_zep_devs_git_reaches_the_sandbox_only_through_its_ssh_config() -> None:
    command = repositories.ssh_environment(PATHS)["GIT_SSH_COMMAND"]
    assert shlex.split(command) == [
        "ssh",
        "-F",
        str(PATHS.ssh_config),
        "-o",
        "SetEnv=OPENSHELL_NO_LOGIN_SHELL=1",
    ]


def test_the_sandbox_url_is_stable_so_a_recreated_sandbox_reuses_its_remote() -> None:
    assert repositories.sandbox_url(ALIAS, "hcs") == f"{ALIAS}:~/git/hcs"


# repositories, with real git on both sides


def test_after_link_the_copy_is_on_the_hosts_branch_with_its_tags_identity_and_origin(
    operational_paths: SandboxPaths, sandbox_home: Path, host_repository: Path
) -> None:
    link(operational_paths, host_repository)

    host_head = git("rev-parse", "HEAD", cwd=host_repository)
    assert in_sandbox(sandbox_home, "symbolic-ref", "--short", "HEAD") == "will-auth"
    assert in_sandbox(sandbox_home, "rev-parse", "HEAD") == host_head
    assert in_sandbox(sandbox_home, "tag") == "v1.0.0"
    assert in_sandbox(sandbox_home, "describe", "--tags") == git(
        "describe", "--tags", cwd=host_repository
    )
    assert in_sandbox(sandbox_home, "config", "user.name") == "Will"
    assert in_sandbox(sandbox_home, "config", "user.email") == "will@example.org"
    assert in_sandbox(sandbox_home, "config", "remote.origin.url") == git(
        "remote", "get-url", "origin", cwd=host_repository
    )
    assert repositories.listed(operational_paths) == [
        (host_repository / ".git").resolve()
    ]


def test_the_copy_has_no_upstream(
    operational_paths: SandboxPaths, sandbox_home: Path, host_repository: Path
) -> None:
    link(operational_paths, host_repository)

    assert (
        in_sandbox(sandbox_home, "for-each-ref", "--format=%(upstream)", "refs/heads")
        == ""
    )


def test_a_host_push_lands_only_in_the_sandboxs_host_refs_and_a_rebased_branch_needs_no_force(
    operational_paths: SandboxPaths, sandbox_home: Path, host_repository: Path
) -> None:
    link(operational_paths, host_repository)
    agents = agent_commits(sandbox_home, "agent")
    before = refs(copy(sandbox_home))

    git(
        "commit",
        "-q",
        "--amend",
        "-m",
        "Start token auth, rebased",
        cwd=host_repository,
    )
    rebased = git("rev-parse", "HEAD", cwd=host_repository)
    git("switch", "-q", "-c", "feature", cwd=host_repository)
    git("push", "-q", SANDBOX, "will-auth", cwd=host_repository)
    git("push", "-q", SANDBOX, "feature", "main", cwd=host_repository)

    after = refs(copy(sandbox_home))
    main = git("rev-parse", "main", cwd=host_repository)
    assert after == before | {
        "refs/remotes/host/will-auth": rebased,
        "refs/remotes/host/feature": rebased,
        "refs/remotes/host/main": main,
    }
    assert after["refs/heads/will-auth"] == agents


def test_a_host_fetch_changes_only_the_sandboxs_remote_tracking_refs_and_brings_no_tag(
    operational_paths: SandboxPaths, sandbox_home: Path, host_repository: Path
) -> None:
    link(operational_paths, host_repository)
    agents = agent_commits(sandbox_home, "agent")
    in_sandbox(sandbox_home, "tag", "-a", "agent-tag", "-m", "agent")
    in_sandbox(sandbox_home, "switch", "-q", "-c", "agent-branch")
    branch = agent_commits(sandbox_home, "branch")
    before = refs(host_repository)
    config = (host_repository / ".git/config").read_text()

    git("fetch", "-q", SANDBOX, cwd=host_repository)

    assert refs(host_repository) == before | {
        f"refs/remotes/{SANDBOX}/will-auth": agents,
        f"refs/remotes/{SANDBOX}/agent-branch": branch,
        # git 2.48+ records the copy's HEAD (remote.<name>.followRemoteHEAD=create).
        f"refs/remotes/{SANDBOX}/HEAD": branch,
    }
    assert (host_repository / ".git/config").read_text() == config


def _detached(repository: Path, other: Path) -> Path:
    git("switch", "-q", "--detach", cwd=repository)
    return repository


def _without_email(repository: Path, other: Path) -> Path:
    git("config", "--unset", "user.email", cwd=repository)
    return repository


def _second_worktree(repository: Path, other: Path) -> Path:
    worktree = other / "hcs-feature"
    git("worktree", "add", "-q", "-b", "feature", str(worktree), cwd=repository)
    return worktree


def _same_name(repository: Path, other: Path) -> Path:
    clone = other / "hosting-capacity-service"
    git("clone", "-q", str(repository), str(clone))
    git("config", "user.name", "Will", cwd=clone)
    git("config", "user.email", "will@example.org", cwd=clone)
    return clone


def _foreign_remote(repository: Path, other: Path) -> Path:
    git("remote", "add", SANDBOX, "https://example.org/hcs.git", cwd=repository)
    return repository


@pytest.mark.parametrize(
    ("linked_first", "prepare", "message"),
    [
        (False, _detached, "check out a branch first"),
        (False, _without_email, "it has no user.email"),
        (True, _second_worktree, "it is linked to Sandbox hcs-auth; push more with"),
        (True, _same_name, "Sandbox name hosting-capacity-service is taken"),
        (False, _foreign_remote, "remote hcs-auth is not this Sandbox's"),
    ],
    ids=["detached", "no-identity", "second-worktree", "name-taken", "foreign-remote"],
)
def test_link_refuses_a_repository_it_cannot_link_and_changes_nothing(
    operational_paths: SandboxPaths,
    sandbox_home: Path,
    host_repository: Path,
    tmp_path: Path,
    linked_first: bool,
    prepare: Callable[[Path, Path], Path],
    message: str,
) -> None:
    if linked_first:
        link(operational_paths, host_repository)
    path = prepare(host_repository, tmp_path / "other")
    before = (refs(host_repository), (host_repository / ".git/config").read_text())
    listed = repositories.listed(operational_paths)

    with pytest.raises(ZepDevError, match=message):
        link(operational_paths, path)

    assert (
        refs(host_repository),
        (host_repository / ".git/config").read_text(),
    ) == before
    assert repositories.listed(operational_paths) == listed


def test_a_sandbox_name_outside_letters_digits_dot_underscore_and_hyphen_is_refused(
    isolated_home: Path,
) -> None:
    repository = init_repository(isolated_home / "git" / "my hcs")
    with pytest.raises(ZepDevError, match="Sandbox name 'my hcs' must be letters"):
        repositories.resolve(repository)


def test_a_directory_outside_a_working_tree_is_refused(isolated_home: Path) -> None:
    with pytest.raises(ZepDevError, match="it is not a git working tree"):
        repositories.resolve(isolated_home)


def test_link_rerun_after_a_partial_failure_finishes_it(
    operational_paths: SandboxPaths,
    sandbox_home: Path,
    host_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = repositories.run_in_sandbox

    def checkout_fails(paths: SandboxPaths, alias: str, script: str, *args: str) -> str:
        if "show-ref" in script:
            raise subprocess.CalledProcessError(1, "sh", stderr="switch failed")
        return local(paths, alias, script, *args)

    replace(monkeypatch, RUN_IN_SANDBOX)(checkout_fails)
    with pytest.raises(
        ZepDevError, match="checking out will-auth in the Sandbox failed"
    ):
        link(operational_paths, host_repository)
    assert repositories.listed(operational_paths) == []

    replace(monkeypatch, RUN_IN_SANDBOX)(local)
    link(operational_paths, host_repository)

    assert in_sandbox(sandbox_home, "rev-parse", "HEAD") == git(
        "rev-parse", "HEAD", cwd=host_repository
    )
    assert repositories.listed(operational_paths) == [
        (host_repository / ".git").resolve()
    ]


def test_link_after_unlink_reuses_the_remote_and_keeps_its_fetched_refs(
    operational_paths: SandboxPaths, sandbox_home: Path, host_repository: Path
) -> None:
    repository = link(operational_paths, host_repository)
    agents = agent_commits(sandbox_home, "agent")
    repositories.unlink(operational_paths, SANDBOX, repository.common_dir)
    config = (host_repository / ".git/config").read_text()

    link(operational_paths, host_repository)

    assert (host_repository / ".git/config").read_text() == config
    assert refs(host_repository)[f"refs/remotes/{SANDBOX}/will-auth"] == agents
    assert in_sandbox(sandbox_home, "rev-parse", "HEAD") == git(
        "rev-parse", "HEAD", cwd=host_repository
    )


def test_unlink_fetches_uncommitted_work_as_a_branch_then_deletes_the_copy_and_keeps_the_remote(
    operational_paths: SandboxPaths, sandbox_home: Path, host_repository: Path
) -> None:
    repository = link(operational_paths, host_repository)
    (copy(sandbox_home) / "auth.py").write_text("token = 'changed'\n")
    (copy(sandbox_home) / "new.py").write_text("new\n")

    repositories.unlink(operational_paths, SANDBOX, repository.common_dir)

    uncommitted = f"{SANDBOX}/zep-dev/uncommitted"
    assert (
        git("show", f"{uncommitted}:auth.py", cwd=host_repository)
        == "token = 'changed'"
    )
    assert git("show", f"{uncommitted}:new.py", cwd=host_repository) == "new"
    assert not copy(sandbox_home).exists()
    assert repositories.listed(operational_paths) == []
    assert git("remote", cwd=host_repository).splitlines() == [SANDBOX, "origin"]


def test_a_failed_fetch_during_unlink_removes_nothing(
    operational_paths: SandboxPaths,
    sandbox_home: Path,
    host_repository: Path,
    fail_fetches: Callable[[], None],
) -> None:
    repository = link(operational_paths, host_repository)
    fail_fetches()

    with pytest.raises(ZepDevError, match=f"git fetch {SANDBOX} failed"):
        repositories.unlink(operational_paths, SANDBOX, repository.common_dir)

    assert copy(sandbox_home).is_dir()
    assert repositories.listed(operational_paths) == [repository.common_dir]


def test_unlink_refuses_a_repository_that_is_not_linked(
    operational_paths: SandboxPaths, host_repository: Path
) -> None:
    with pytest.raises(ZepDevError, match="it is not linked to Sandbox hcs-auth"):
        repositories.unlink(operational_paths, SANDBOX, host_repository / ".git")


def test_the_sandboxs_github_origin_resolves_to_https(
    operational_paths: SandboxPaths, sandbox_home: Path, host_repository: Path
) -> None:
    link(operational_paths, host_repository)

    assert (
        in_sandbox(sandbox_home, "ls-remote", "--get-url", "origin")
        == "https://github.com/zepben/hosting-capacity-service.git"
    )


HINT = (
    "git fetch needs this line at the top of {home}/.ssh/config, before any Host block:\n"
    "  Include /state/zep-dev/sandboxes/*/ssh_config"
)


@pytest.mark.parametrize(
    ("config", "hint"),
    [
        (None, HINT),
        ("Host example\n", HINT),
        ("Include ~/.local/state/zep-dev/sandboxes/*/ssh_config\n", None),
    ],
    ids=["missing", "without-include", "with-include"],
)
def test_the_include_hint_is_given_until_ssh_config_includes_the_sandboxes(
    isolated_home: Path, config: str | None, hint: str | None
) -> None:
    if config is not None:
        (isolated_home / ".ssh").mkdir()
        (isolated_home / ".ssh/config").write_text(config)

    assert repositories.include_hint(isolated_home, PATHS) == (
        hint and hint.format(home=isolated_home)
    )
