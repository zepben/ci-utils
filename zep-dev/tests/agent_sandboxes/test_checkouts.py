from pathlib import Path

import pytest

from tests.support.git import init_repository
from zep_dev.agent_sandboxes import checkouts
from zep_dev.errors import ZepDevError


def test_checkout_defaults_to_the_working_tree_containing_the_current_directory(
    checkout: Path, isolated_home: Path
) -> None:
    (checkout / "src").mkdir()
    assert checkouts.resolve([], cwd=checkout / "src") == (checkout,)


def test_checkout_is_resolved_to_its_real_path(
    checkout: Path, isolated_home: Path
) -> None:
    link = isolated_home / "link"
    link.symlink_to(checkout)
    assert checkouts.resolve([link], cwd=isolated_home) == (checkout,)


def test_checkout_outside_home_is_accepted(tmp_path: Path, isolated_home: Path) -> None:
    elsewhere = init_repository(tmp_path / "elsewhere")
    assert checkouts.resolve([elsewhere], cwd=isolated_home) == (elsewhere,)


def test_checkout_must_be_the_top_of_a_working_tree(
    checkout: Path, isolated_home: Path
) -> None:
    (checkout / "src").mkdir()
    with pytest.raises(ZepDevError, match="top of a Git working tree"):
        checkouts.resolve([checkout / "src"], cwd=isolated_home)


def test_linked_worktree_is_refused(checkout: Path, isolated_home: Path) -> None:
    worktree = isolated_home / "git" / "hcs-feature"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {checkout}/.git/worktrees/feature\n")
    with pytest.raises(ZepDevError, match="with a .git directory"):
        checkouts.resolve([worktree], cwd=isolated_home)


def test_missing_checkout_is_refused(isolated_home: Path) -> None:
    with pytest.raises(ZepDevError, match="is not a directory"):
        checkouts.resolve([isolated_home / "missing"], cwd=isolated_home)


def test_checkout_given_twice_is_refused(checkout: Path, isolated_home: Path) -> None:
    with pytest.raises(ZepDevError, match="given more than once"):
        checkouts.resolve([checkout, checkout], cwd=isolated_home)


def test_outside_a_working_tree_a_checkout_must_be_given(isolated_home: Path) -> None:
    with pytest.raises(ZepDevError, match="pass --checkout"):
        checkouts.resolve([], cwd=isolated_home)
