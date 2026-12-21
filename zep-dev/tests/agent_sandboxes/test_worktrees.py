from pathlib import Path

import pytest

from tests.support.git import commit_all, git, init_repository, refs
from tests.support.openshell import SANDBOX
from zep_dev.agent_sandboxes import worktrees
from zep_dev.agent_sandboxes.spec import Worktree, sandbox_name
from zep_dev.errors import ZepDevError


@pytest.fixture
def managed(host_repository: Path) -> Worktree:
    plan = worktrees.plan(host_repository, SANDBOX)
    worktrees.create(plan)
    return plan.worktree


def test_preflight_selects_the_commit_without_creating_a_branch_or_directory(
    host_repository: Path,
) -> None:
    before = refs(host_repository)
    (host_repository / "only-on-host").touch()
    plan = worktrees.plan(host_repository, SANDBOX)
    assert refs(host_repository) == before
    assert not plan.worktree.directory.exists()
    git("switch", "--detach", "HEAD^", cwd=host_repository)
    worktrees.create(plan)
    tree = plan.worktree.directory
    assert git("rev-parse", "HEAD", cwd=tree) == before["refs/heads/will-auth"]
    assert not (tree / "only-on-host").exists()
    assert plan.worktree.lock_reason in git(
        "worktree", "list", "--porcelain", cwd=host_repository
    )


def test_removal_preserves_the_branch_and_recreation_reuses_it(
    host_repository: Path, managed: Worktree
) -> None:
    head = commit_all(managed.directory, "Agent work")
    (managed.directory / "ignored.cache").touch()
    (managed.common_dir / "info/exclude").write_text("ignored.cache\n")
    worktrees.remove(managed, discard=False)
    assert not managed.directory.exists()
    assert refs(host_repository)[f"refs/heads/{SANDBOX}"] == head
    plan = worktrees.plan(host_repository, SANDBOX)
    assert plan.start_commit is None
    worktrees.create(plan)
    assert git("rev-parse", "HEAD", cwd=managed.directory) == head
    assert git("branch", "--show-current", cwd=managed.directory) == SANDBOX


def test_two_worktrees_share_commits_but_not_indexes_or_working_files(
    host_repository: Path, managed: Worktree
) -> None:
    other = worktrees.plan(host_repository, sandbox_name("parallel"))
    worktrees.create(other)
    (managed.directory / "change").touch()
    git("add", "change", cwd=managed.directory)
    for root in (host_repository, other.worktree.directory):
        assert git("status", "--porcelain", cwd=root) == ""
        assert not (root / "change").exists()
    head = commit_all(managed.directory, "Agent change")
    assert refs(other.worktree.directory)[f"refs/heads/{SANDBOX}"] == head
    worktrees.remove(other.worktree, discard=False)
    assert (managed.directory / "change").exists()


@pytest.mark.parametrize("state", ["modified", "untracked", "staged", "detached"])
def test_only_discard_can_remove_unfinished_work(
    host_repository: Path, managed: Worktree, state: str
) -> None:
    tree = managed.directory
    if state == "detached":
        git("switch", "--detach", cwd=tree)
    elif state == "modified":
        (tree / "README.md").write_text("modified")
    else:
        (tree / "new").touch()
        if state == "staged":
            git("add", "new", cwd=tree)
    before = refs(host_repository)
    with pytest.raises(ZepDevError, match="detached|uncommitted"):
        worktrees.remove(managed, discard=False)
    assert tree.is_dir()
    worktrees.remove(managed, discard=True)
    assert not tree.exists()
    assert refs(host_repository) == before


def test_a_host_stash_does_not_block_worktree_removal(
    host_repository: Path, managed: Worktree
) -> None:
    (host_repository / "README.md").write_text("unrelated")
    git("stash", cwd=host_repository)
    before = refs(host_repository)
    worktrees.remove(managed, discard=False)
    assert refs(host_repository) == before


@pytest.mark.parametrize(
    "replacement", ["unlocked", "new-lock", "ordinary-directory", "symlink", "missing"]
)
def test_discard_refuses_unverified_ownership(
    host_repository: Path, managed: Worktree, replacement: str
) -> None:
    tree = managed.directory
    if replacement == "missing":
        tree.rename(tree.with_name("elsewhere"))
    else:
        git("worktree", "unlock", str(tree), cwd=host_repository)
        if replacement != "unlocked":
            git("worktree", "remove", str(tree), cwd=host_repository)
            if replacement == "new-lock":
                worktrees.create(worktrees.plan(host_repository, SANDBOX))
            elif replacement == "symlink":
                tree.symlink_to(host_repository)
            else:
                tree.mkdir()
        (tree / "keep").touch()
    with pytest.raises(ZepDevError, match="ownership|symlink|missing"):
        worktrees.remove(managed, discard=True)
    if replacement != "missing":
        assert (tree / "keep").exists()


def test_branch_checked_out_elsewhere_is_refused(host_repository: Path) -> None:
    with pytest.raises(ZepDevError, match="already checked out"):
        worktrees.plan(host_repository, sandbox_name("will-auth"))


def test_an_unborn_starting_commit_is_refused(tmp_path: Path) -> None:
    repo = init_repository(tmp_path / "repo")
    with pytest.raises(ZepDevError, match="no commit"):
        worktrees.plan(repo, SANDBOX)


def test_a_gitfile_pointing_at_another_registration_blocks_discard(
    host_repository: Path,
    managed: Worktree,
) -> None:
    other = worktrees.plan(host_repository, sandbox_name("another"))
    worktrees.create(other)
    (managed.directory / ".git").write_bytes(
        (other.worktree.directory / ".git").read_bytes()
    )
    with pytest.raises(ZepDevError, match="registration"):
        worktrees.check_before_destruction(managed, discard=True)


def test_detached_host_head_can_start_a_new_branch(host_repository: Path) -> None:
    git("switch", "--detach", "HEAD^", cwd=host_repository)
    planned = worktrees.plan(host_repository, SANDBOX)
    worktrees.create(planned)
    assert git("branch", "--show-current", cwd=planned.worktree.directory) == SANDBOX
    assert git("rev-parse", "HEAD", cwd=planned.worktree.directory) == git(
        "rev-parse", "HEAD", cwd=host_repository
    )


def test_existing_destination_is_not_adopted_even_if_empty(
    host_repository: Path,
) -> None:
    tree = worktrees.plan(host_repository, SANDBOX).worktree
    tree.directory.mkdir(parents=True)
    with pytest.raises(ZepDevError, match="already exists"):
        worktrees.plan(host_repository, SANDBOX)
    assert not any(tree.directory.iterdir())
