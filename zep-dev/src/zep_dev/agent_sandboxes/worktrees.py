"""Provision and remove locked Host worktrees. Never reset or delete a branch."""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from zep_dev.agent_sandboxes.repositories import (
    checked_origin,
    git_setting,
    run_git,
    sandbox_repository_name,
    working_tree,
)
from zep_dev.agent_sandboxes.spec import REPOSITORIES_DIR, SandboxName, Worktree
from zep_dev.errors import ZepDevError


@dataclass(frozen=True)
class WorktreePlan:
    worktree: Worktree
    # None means check out the existing local branch, not the Host's current HEAD.
    start_commit: str | None
    user_name: str
    user_email: str


def _git(tree: Worktree, *args: str) -> str:
    result = run_git(f"--git-dir={tree.common_dir}", "worktree", *args)
    if result.returncode:
        raise ZepDevError(
            f"Worktree {tree.directory}: git worktree {args[0]} failed: {result.stderr.strip()}"
        )
    return result.stdout


def _registrations(tree: Worktree) -> dict[Path, dict[str, str]]:
    # -z leaves paths unquoted and separates registrations with a double NUL.
    records = _git(tree, "list", "--porcelain", "-z")
    registrations = {}
    for record in records.rstrip("\0").split("\0\0"):
        fields = {}
        for field in record.split("\0"):
            key, _, value = field.partition(" ")
            fields[key] = value
        if not fields.get("worktree"):
            raise ZepDevError(
                f"Cannot read Git worktree registrations for {tree.common_dir}"
            )
        registrations[Path(fields["worktree"])] = fields
    return registrations


def _check_paths(tree: Worktree) -> None:
    if (
        tree.directory.resolve() != tree.directory
        or tree.common_dir.resolve() != tree.common_dir
    ):
        raise ZepDevError(
            f"Worktree {tree.directory}: refusing a symlink in the Worktree or common directory path"
        )


def plan(path: Path, sandbox: SandboxName) -> WorktreePlan:
    root, common = working_tree(path)
    sandbox_repository_name(common)
    # The VM mounts the common directory at its own path. ":" separates entries of
    # ZEP_DEV_WORKTREE_GIT_DIRS, Worktree.directory assumes <repo>/.git, and a path
    # under ~/git would collide with the Sandbox's own repository mounts.
    if (
        common.name != ".git"
        or common.parent.name == "worktrees"
        or ":" in str(common)
        or common.is_relative_to(REPOSITORIES_DIR)
    ):
        raise ZepDevError(
            f"Repository {root}: cannot share Git common directory {common} with the VM"
        )
    # The shared .git/config exposes the origin URL to the Agent.
    checked_origin(root)
    tree = Worktree(common_dir=common, sandbox=sandbox, ownership_id=uuid4())
    _check_paths(tree)
    registrations = _registrations(tree)
    if any("bare" in fields for fields in registrations.values()):
        raise ZepDevError(
            f"Repository {root}: bare repositories are not supported for Worktrees"
        )
    if tree.directory.exists() or tree.directory in registrations:
        raise ZepDevError(f"Worktree {tree.directory} already exists or is registered")
    ref = f"refs/heads/{sandbox}"
    for location, fields in registrations.items():
        if fields.get("branch") == ref:
            raise ZepDevError(f"Branch {sandbox} is already checked out at {location}")
    branch = run_git(f"--git-dir={common}", "show-ref", "--verify", "--quiet", ref)
    if branch.returncode not in (0, 1):
        raise ZepDevError(f"Repository {root}: cannot check branch {sandbox}")
    start_commit = None
    if branch.returncode == 1:
        head = run_git("-C", str(root), "rev-parse", "--verify", "HEAD^{commit}")
        if head.returncode:
            raise ZepDevError(
                f"Repository {root}: no commit to start branch {sandbox} from"
            )
        start_commit = head.stdout.strip()
    return WorktreePlan(
        tree,
        start_commit,
        git_setting(root, "user.name"),
        git_setting(root, "user.email"),
    )


def create(plan: WorktreePlan) -> None:
    tree = plan.worktree
    _check_paths(tree)
    if tree.directory.exists():
        raise ZepDevError(f"Worktree {tree.directory} already exists")
    branch = tree.sandbox
    checkout = (
        (str(tree.directory), branch)
        if plan.start_commit is None
        else ("--no-track", "-b", branch, str(tree.directory), plan.start_commit)
    )
    # Other Sandboxes see this registration but not the files. The lock keeps Git
    # from pruning it; the unique reason distinguishes recreation at the same path.
    # Absolute paths regardless of worktree.useRelativePaths: the VM mounts them as is.
    _git(
        tree,
        "add",
        "--no-relative-paths",
        "--no-guess-remote",
        "--lock",
        "--reason",
        tree.lock_reason,
        *checkout,
    )


def _matches_registration(tree: Worktree) -> bool:
    # Siblings share the same common directory. Check the reverse pointer too:
    # a copied gitfile must not make us check another worktree's index before deletion.
    marker = tree.directory / ".git"
    if not marker.is_file() or marker.is_symlink():
        return False
    git_dir = run_git("-C", str(tree.directory), "rev-parse", "--absolute-git-dir")
    admin = Path(git_dir.stdout.rstrip("\n"))
    if (
        git_dir.returncode
        or admin.parent != tree.common_dir / "worktrees"
        or admin.resolve() != admin
    ):
        return False
    try:
        return (admin / "gitdir").read_text().rstrip("\n") == str(marker)
    except (OSError, UnicodeError):
        return False


def check_before_destruction(tree: Worktree, *, discard: bool) -> bool:
    """Return False only for an unprovisioned or already removed Worktree."""
    _check_paths(tree)
    registration = _registrations(tree).get(tree.directory)
    if registration is None and not tree.directory.exists():
        return False
    if registration is None or registration.get("locked") != tree.lock_reason:
        raise ZepDevError(f"Worktree {tree.directory}: cannot verify Sandbox ownership")
    if not _matches_registration(tree) or working_tree(tree.directory) != (
        tree.directory,
        tree.common_dir,
    ):
        raise ZepDevError(
            f"Worktree {tree.directory}: missing or inconsistent Git registration"
        )
    if not discard:
        if "branch" not in registration:
            raise ZepDevError(
                f"Worktree {tree.directory}: detached HEAD; check out a branch first"
            )
        status = run_git(
            "--no-optional-locks",
            "-C",
            str(tree.directory),
            "status",
            "--porcelain",
            "--untracked-files=normal",
        )
        if status.returncode or status.stdout:
            raise ZepDevError(
                f"Worktree {tree.directory}: uncommitted changes or unreadable status"
            )
    return True


def remove(tree: Worktree, *, discard: bool) -> None:
    # Recheck after Sandbox deletion, before operating on the Host filesystem.
    if not check_before_destruction(tree, discard=discard):
        return
    if discard:
        # --force twice removes a locked worktree without unlocking it, so a worktree
        # recreated at this path after the check keeps its lock.
        _git(tree, "remove", "--force", "--force", str(tree.directory))
    else:
        _git(tree, "unlock", str(tree.directory))
        try:
            _git(tree, "remove", str(tree.directory))
        except ZepDevError:
            _git(tree, "lock", "--reason", tree.lock_reason, str(tree.directory))
            raise
