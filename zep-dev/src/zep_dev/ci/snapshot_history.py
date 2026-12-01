"""First-parent commit ranges between tagged snapshot publications."""

from dataclasses import dataclass
from typing import Self

from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.execution import execute

DEFAULT_TAG_PREFIX = "snapshot/v"
DEFAULT_MAX_COMMITS = 100


@dataclass(frozen=True)
class SnapshotHistory:
    """Captured commit SHAs from a publication, newest first, and snapshot boundaries.

    read() captures at most one more commit than the limit. Queries exclude the
    preceding snapshot boundary and refuse oversized ranges rather than truncate.
    """

    entries: tuple[str, ...]
    snapshot_commits: frozenset[str]
    max_commits: int = DEFAULT_MAX_COMMITS

    @classmethod
    def read(
        cls,
        version: str,
        *,
        tag_prefix: str = DEFAULT_TAG_PREFIX,
        max_commits: int = DEFAULT_MAX_COMMITS,
    ) -> Self:
        """Capture a publication's history using locally available snapshot tags."""
        if not tag_prefix:
            raise ValueError("The snapshot tag prefix must not be empty")
        if max_commits <= 0:
            raise ValueError("The snapshot commit limit must be positive")

        shallow = execute(
            "git",
            "rev-parse",
            "--is-shallow-repository",
            capture_stdout=True,
            skip_resolve=True,
        ).stdout.strip()
        if shallow == "true":
            raise ZepDevError(
                "Snapshot history requires complete Git history; use fetch-depth: 0 "
                "in checkout or fetch the missing history before running it"
            )

        result = execute(
            "git",
            "show-ref",
            "--tags",
            "--dereference",
            check=False,
            capture_stdout=True,
            capture_stderr=True,
            skip_resolve=True,
        )
        # show-ref returns 1 when there are no tags, rather than an empty success.
        if result.returncode not in (0, 1):
            raise ZepDevError(f"Cannot read snapshot tags: {result.stderr.strip()}")
        refs: dict[str, str] = {}
        namespace = f"refs/tags/{tag_prefix}"
        for line in result.stdout.splitlines():
            sha, ref = line.split(" ", 1)
            if ref.startswith(namespace):
                name = ref.removesuffix("^{}")
                # Annotated tags have an additional peeled entry. Prefer its target
                # over the tag object, regardless of the order of the output.
                if ref.endswith("^{}") or name not in refs:
                    refs[name] = sha

        tag = f"{namespace}{version}"
        if tag not in refs:
            raise ZepDevError(
                f"Snapshot tag {tag.removeprefix('refs/tags/')} is missing; "
                "fetch snapshot tags before reading history"
            )
        target = execute(
            "git",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{refs[tag]}^{{commit}}",
            check=False,
            capture_stdout=True,
            capture_stderr=True,
            skip_resolve=True,
        )
        if target.returncode:
            raise ZepDevError(f"Snapshot tag {tag} does not identify a commit")
        output = execute(
            "git",
            "log",
            "--first-parent",
            f"--max-count={max_commits + 1}",
            "--format=%H",
            target.stdout.strip(),
            "--",
            capture_stdout=True,
            skip_resolve=True,
        ).stdout
        return cls(tuple(output.splitlines()), frozenset(refs.values()), max_commits)

    def published_commits(self) -> list[str]:
        """Include this publication and stop before the preceding snapshot, or root."""
        commits: list[str] = []
        for sha in self.entries:
            if commits and sha in self.snapshot_commits:
                break
            commits.append(sha)
        if len(commits) > self.max_commits:
            raise ZepDevError(
                f"Snapshot range contains more than {self.max_commits} first-parent "
                "commits; refusing to return an incomplete range"
            )
        return commits
