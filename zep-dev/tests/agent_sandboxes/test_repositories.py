import shlex
import subprocess
from pathlib import Path

import pytest

from tests.support.git import git, init_repository, refs
from tests.support.openshell import ALIAS, SANDBOX, sandbox_environment
from zep_dev.agent_sandboxes import repositories
from zep_dev.agent_sandboxes.repositories import HostRepository
from zep_dev.agent_sandboxes.spec import Bind, RepositorySelection, SandboxHostPaths
from zep_dev.errors import ZepDevError

PATHS = SandboxHostPaths(Path("/state/zep-dev/sandboxes/hcs-auth"))


def clone(paths: SandboxHostPaths, path: Path) -> HostRepository:
    repository = repositories.resolve(path)
    repositories.clone(paths, SANDBOX, repository)
    return repository


def sandbox_repository(sandbox_home: Path) -> Path:
    return sandbox_home / "git" / "hosting-capacity-service"


def in_sandbox(sandbox_home: Path, *args: str) -> str:
    """Git in the Sandbox repository, run as the Agent would."""
    return subprocess.run(
        ["git", *args],
        cwd=sandbox_repository(sandbox_home),
        env=sandbox_environment(sandbox_home),
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def agent_commits(sandbox_home: Path, message: str) -> str:
    (sandbox_repository(sandbox_home) / f"{message}.txt").write_text(message)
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
def test_the_sandbox_repository_name_comes_from_the_host_common_dir(
    common_dir: str, name: str
) -> None:
    assert repositories.sandbox_repository_name(Path(common_dir)) == name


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


def test_clone_gives_the_sandbox_repository_the_host_branch_tags_identity_and_origin(
    operational_paths: SandboxHostPaths, sandbox_home: Path, host_repository: Path
) -> None:
    clone(operational_paths, host_repository)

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


def test_the_sandbox_repository_branch_has_no_upstream(
    operational_paths: SandboxHostPaths, sandbox_home: Path, host_repository: Path
) -> None:
    clone(operational_paths, host_repository)

    assert (
        in_sandbox(sandbox_home, "for-each-ref", "--format=%(upstream)", "refs/heads")
        == ""
    )


def test_a_host_push_lands_only_in_the_sandboxs_host_refs_and_a_rebased_branch_needs_no_force(
    operational_paths: SandboxHostPaths, sandbox_home: Path, host_repository: Path
) -> None:
    clone(operational_paths, host_repository)
    agents = agent_commits(sandbox_home, "agent")
    before = refs(sandbox_repository(sandbox_home))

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

    after = refs(sandbox_repository(sandbox_home))
    main = git("rev-parse", "main", cwd=host_repository)
    assert after == before | {
        "refs/remotes/host/will-auth": rebased,
        "refs/remotes/host/feature": rebased,
        "refs/remotes/host/main": main,
    }
    assert after["refs/heads/will-auth"] == agents


def test_a_host_fetch_changes_only_the_sandboxs_remote_tracking_refs_and_brings_no_tag(
    operational_paths: SandboxHostPaths, sandbox_home: Path, host_repository: Path
) -> None:
    clone(operational_paths, host_repository)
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
        # git 2.48+ records the Sandbox repository's HEAD (remote.<name>.followRemoteHEAD=create).
        f"refs/remotes/{SANDBOX}/HEAD": branch,
    }
    assert (host_repository / ".git/config").read_text() == config


@pytest.mark.parametrize(
    ("prepare", "message"),
    [
        (("switch", "-q", "--detach"), "check out a branch first"),
        (("config", "--unset", "user.email"), "it has no user.email"),
        (
            ("remote", "add", SANDBOX, "https://example.org/hcs.git"),
            "remote hcs-auth is not this Sandbox's",
        ),
    ],
    ids=["detached", "no-identity", "foreign-remote"],
)
def test_invalid_clone_inputs_leave_host_refs_and_config_unchanged(
    operational_paths: SandboxHostPaths,
    sandbox_home: Path,
    host_repository: Path,
    prepare: tuple[str, ...],
    message: str,
) -> None:
    git(*prepare, cwd=host_repository)
    before = (refs(host_repository), (host_repository / ".git/config").read_text())

    with pytest.raises(ZepDevError, match=message):
        clone(operational_paths, host_repository)

    assert (
        refs(host_repository),
        (host_repository / ".git/config").read_text(),
    ) == before


def test_resolve_refuses_a_sandbox_repository_name_containing_spaces(
    isolated_home: Path,
) -> None:
    repository = init_repository(isolated_home / "git" / "my hcs")
    with pytest.raises(
        ZepDevError, match="Sandbox repository name 'my hcs' must be letters"
    ):
        repositories.resolve(repository)


def test_a_directory_outside_a_working_tree_is_refused(isolated_home: Path) -> None:
    with pytest.raises(ZepDevError, match="it is not a git working tree"):
        repositories.resolve(isolated_home)


def test_a_recreated_sandbox_reuses_the_remote_and_keeps_its_fetched_refs(
    operational_paths: SandboxHostPaths, sandbox_home: Path, host_repository: Path
) -> None:
    repository = clone(operational_paths, host_repository)
    agents = agent_commits(sandbox_home, "agent")
    repositories.fetch_branches(operational_paths, SANDBOX, repository.common_dir)
    (sandbox_home / "git").rename(sandbox_home / "previous-sandbox")
    config = (host_repository / ".git/config").read_text()

    clone(operational_paths, host_repository)

    assert (host_repository / ".git/config").read_text() == config
    assert refs(host_repository)[f"refs/remotes/{SANDBOX}/will-auth"] == agents
    assert in_sandbox(sandbox_home, "rev-parse", "HEAD") == git(
        "rev-parse", "HEAD", cwd=host_repository
    )


@pytest.mark.parametrize(
    "state", ["staged", "unstaged", "untracked", "detached", "stash", "broken-index"]
)
def test_unfinished_or_unreadable_work_blocks_destruction_without_creating_a_commit(
    operational_paths: SandboxHostPaths,
    sandbox_home: Path,
    host_repository: Path,
    state: str,
) -> None:
    repository = clone(operational_paths, host_repository)
    tree = sandbox_repository(sandbox_home)
    if state == "untracked":
        (tree / "new.py").write_text("new")
        in_sandbox(sandbox_home, "config", "status.showUntrackedFiles", "no")
    elif state == "detached":
        in_sandbox(sandbox_home, "switch", "--detach")
        agent_commits(sandbox_home, "detached")
    elif state == "broken-index":
        (tree / ".git/index").write_bytes(b"broken")
    else:
        (tree / "auth.py").write_text("changed")
        if state == "staged":
            in_sandbox(sandbox_home, "add", "auth.py")
        if state == "stash":
            in_sandbox(sandbox_home, "stash")
    before = refs(tree)
    with pytest.raises(
        ZepDevError,
        match="Sandbox repository hosting-capacity-service: checking for unfinished work failed",
    ):
        repositories.check_before_destruction(
            operational_paths, SANDBOX, repository.common_dir
        )
    assert refs(tree) == before


@pytest.mark.parametrize("remote", ["missing", "changed-mapping"])
def test_only_branches_are_fetched_even_without_the_original_remote_configuration(
    operational_paths: SandboxHostPaths,
    sandbox_home: Path,
    host_repository: Path,
    remote: str,
) -> None:
    repository = clone(operational_paths, host_repository)
    if remote == "missing":
        git("remote", "remove", SANDBOX, cwd=host_repository)
    else:
        git(
            "config",
            f"remote.{SANDBOX}.fetch",
            "refs/heads/*:refs/heads/other/*",
            cwd=host_repository,
        )
    first = agent_commits(sandbox_home, "first")
    in_sandbox(sandbox_home, "tag", "agent-tag")
    in_sandbox(sandbox_home, "switch", "-c", "another")
    second = agent_commits(sandbox_home, "second")
    (sandbox_repository(sandbox_home) / ".git/info/exclude").write_text("ignored\n")
    (sandbox_repository(sandbox_home) / "ignored").touch()
    before = refs(host_repository)
    repositories.check_before_destruction(
        operational_paths, SANDBOX, repository.common_dir
    )
    repositories.fetch_branches(operational_paths, SANDBOX, repository.common_dir)
    assert refs(host_repository) == before | {
        f"refs/remotes/{SANDBOX}/will-auth": first,
        f"refs/remotes/{SANDBOX}/another": second,
    }
    assert (sandbox_repository(sandbox_home) / "ignored").exists()


def test_a_repurposed_remote_blocks_destruction(
    operational_paths: SandboxHostPaths, sandbox_home: Path, host_repository: Path
) -> None:
    repository = clone(operational_paths, host_repository)
    git("remote", "set-url", SANDBOX, "https://example.org/other", cwd=host_repository)
    with pytest.raises(ZepDevError, match="not this Sandbox"):
        repositories.check_before_destruction(
            operational_paths, SANDBOX, repository.common_dir
        )


@pytest.mark.parametrize(
    "url", ["https://secret@example.org/repo", "http://user:secret@example.org/repo"]
)
def test_origin_credentials_are_neither_copied_nor_reported(
    host_repository: Path, url: str
) -> None:
    git("remote", "set-url", "origin", url, cwd=host_repository)
    with pytest.raises(ZepDevError, match="credentials") as error:
        repositories.resolve(host_repository)
    assert "secret" not in str(error.value)


def test_the_sandboxs_github_origin_resolves_to_https(
    operational_paths: SandboxHostPaths, sandbox_home: Path, host_repository: Path
) -> None:
    clone(operational_paths, host_repository)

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


@pytest.mark.parametrize(
    "entry",
    [
        "/.git",
        "/srv/..git",
        "/srv/other repo/.git",
        "relative/.git",
        "/srv/hcs/.git\n/other/hcs/.git",
    ],
)
def test_each_recorded_path_must_identify_a_distinct_sandbox_repository(
    operational_paths: SandboxHostPaths, entry: str
) -> None:
    operational_paths.repositories.write_text(entry + "\n")
    with pytest.raises(ZepDevError):
        repositories.recorded(operational_paths)


def test_inherited_git_paths_cannot_redirect_the_selected_repository(
    host_repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = init_repository(tmp_path / "other")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))

    assert repositories.resolve(host_repository).common_dir == host_repository / ".git"
    assert repositories.find_common_dir(host_repository) == host_repository / ".git"


def test_the_requested_directory_must_be_inside_the_discovered_working_tree(
    host_repository: Path, tmp_path: Path
) -> None:
    other = init_repository(tmp_path / "other")
    git("config", "core.worktree", str(other), cwd=host_repository)
    with pytest.raises(ZepDevError, match="outside the working tree"):
        repositories.resolve(host_repository)


def test_bind_resolves_symlinks_without_widening_to_the_repository_root(
    host_repository: Path, tmp_path: Path
) -> None:
    src = host_repository / "src"
    src.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(src)
    assert repositories.resolve_bind(link) == Bind(src)


def test_bind_does_not_inspect_git_metadata(host_repository: Path) -> None:
    git(
        "remote",
        "set-url",
        "origin",
        "https://secret@example.org/repo",
        cwd=host_repository,
    )
    assert repositories.resolve_bind(host_repository) == Bind(host_repository)


def test_bind_requires_an_existing_directory(tmp_path: Path) -> None:
    source = tmp_path / "source"
    with pytest.raises(ZepDevError, match="Cannot bind"):
        repositories.resolve_bind(source)
    source.touch()
    with pytest.raises(ZepDevError, match="not a directory"):
        repositories.resolve_bind(source)


def test_bind_refuses_a_path_the_vm_cannot_share(tmp_path: Path) -> None:
    root = tmp_path / "a:b"
    root.mkdir()
    with pytest.raises(ZepDevError, match="containing ':'"):
        repositories.resolve_bind(root)


def test_bind_cannot_expose_clone_git_metadata(
    host_repository: Path, operational_paths: SandboxHostPaths
) -> None:
    outer = host_repository.parent
    with pytest.raises(ZepDevError, match="overlaps"):
        repositories.resolve_selection(operational_paths, (host_repository,), (outer,))


@pytest.mark.parametrize("reverse", [False, True], ids=["outer-first", "inner-first"])
def test_parent_bind_covers_nested_binds_in_either_order(
    tmp_path: Path, operational_paths: SandboxHostPaths, reverse: bool
) -> None:
    outer = tmp_path / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    binds = (inner, outer) if reverse else (outer, inner)
    _, selected = repositories.resolve_selection(operational_paths, (), binds)
    assert selected == (Bind(outer),)


def test_repeated_binds_and_symlink_aliases_share_one_mount(
    tmp_path: Path, operational_paths: SandboxHostPaths
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(source)
    _, selected = repositories.resolve_selection(
        operational_paths, (), (source, alias, source)
    )
    assert selected == (Bind(source),)


def test_parent_bind_does_not_hide_an_invalid_child(
    tmp_path: Path, operational_paths: SandboxHostPaths
) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    with pytest.raises(ZepDevError, match="Cannot bind"):
        repositories.resolve_selection(
            operational_paths, (), (outer, outer / "missing")
        )


@pytest.mark.parametrize(
    "inside", [False, True], ids=["contains-state", "inside-state"]
)
def test_bind_cannot_overlap_host_state_in_either_direction(
    tmp_path: Path, inside: bool
) -> None:
    state = tmp_path / "state" / "zep-dev"
    paths = SandboxHostPaths(state / "sandboxes/test")
    root = state / "dir" if inside else state.parent
    root.mkdir(parents=True)
    with pytest.raises(ZepDevError, match="overlaps"):
        repositories.resolve_selection(paths, (), (root,))


def test_bind_cannot_expose_operational_files_through_a_symlinked_sandboxes_directory(
    tmp_path: Path, host_repository: Path
) -> None:
    state = tmp_path / "zep-dev"
    state.mkdir()
    relocated = host_repository / "state"
    relocated.mkdir()
    (state / "sandboxes").symlink_to(relocated)
    paths = SandboxHostPaths(state / "sandboxes/test")
    with pytest.raises(ZepDevError, match="overlaps"):
        repositories.resolve_selection(paths, (), (host_repository,))


@pytest.mark.parametrize("legacy", ["", "/srv/project/.git\n"])
def test_existing_sandboxes_have_only_clones(
    operational_paths: SandboxHostPaths, legacy: str
) -> None:
    operational_paths.repositories.write_text(legacy)
    assert repositories.recorded(operational_paths) == RepositorySelection(
        clones=(Path("/srv/project/.git"),) if legacy else (), binds=()
    )


@pytest.mark.parametrize(
    "record",
    [
        '{"binds": []}',
        '{"clones": []}',
        "{",
        '{"clones": ["relative"], "binds": []}',
        '{"clones": [], "binds": ["relative"]}',
    ],
)
def test_invalid_selection_is_not_an_empty_selection(
    operational_paths: SandboxHostPaths, record: str
) -> None:
    operational_paths.repositories.write_text(record)
    with pytest.raises(ZepDevError):
        repositories.recorded(operational_paths)
