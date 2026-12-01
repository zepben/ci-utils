import pytest
from tests.support.execution import FakeExecuteFactory
from tests.support.snapshot_history import snapshot_tags

from zep_dev.ci import snapshot_history
from zep_dev.ci.snapshot_history import SnapshotHistory
from zep_dev.errors import ZepDevError

CURRENT = "a" * 40
CHANGE = "b" * 40
PREVIOUS = "c" * 40
OLDER = "d" * 40
TAG_OBJECT = "e" * 40
VERSION = "1.2.0b4"


def test_publication_stops_before_the_previous_snapshot_and_its_older_commits() -> None:
    history = SnapshotHistory(
        entries=(CURRENT, CHANGE, PREVIOUS, OLDER),
        snapshot_commits=frozenset({CURRENT, PREVIOUS}),
        max_commits=2,
    )

    # The two published commits fit the limit; the boundary and older history do not count.
    assert history.published_commits() == [CURRENT, CHANGE]


def test_first_publication_includes_history_back_to_the_root() -> None:
    history = SnapshotHistory(
        entries=(CURRENT, CHANGE), snapshot_commits=frozenset({CURRENT})
    )

    assert history.published_commits() == [CURRENT, CHANGE]


def test_oversized_ranges_are_refused_rather_than_truncated() -> None:
    history = SnapshotHistory(
        entries=(CURRENT, CHANGE, OLDER),
        snapshot_commits=frozenset({CURRENT}),
        max_commits=2,
    )

    with pytest.raises(ZepDevError, match="more than 2"):
        history.published_commits()


@pytest.mark.parametrize(
    ("prefix", "limit", "message"),
    [("", 100, "prefix"), ("snapshot/v", 0, "positive")],
    ids=["empty-prefix", "nonpositive-limit"],
)
def test_invalid_configuration_is_rejected_before_git_access(
    fake_execute: FakeExecuteFactory, prefix: str, limit: int, message: str
) -> None:
    fake = fake_execute(snapshot_history)

    with pytest.raises(ValueError, match=message):
        SnapshotHistory.read(VERSION, tag_prefix=prefix, max_commits=limit)

    assert fake.calls == []


@pytest.mark.parametrize(
    ("prefix", "limit"),
    [("snapshot/v", 100), ("publications/", 2)],
    ids=["standard-settings", "custom-settings"],
)
def test_queries_use_captured_publication_history_without_further_git_access(
    fake_execute: FakeExecuteFactory, prefix: str, limit: int
) -> None:
    fake = snapshot_tags(
        fake_execute(snapshot_history), VERSION, CURRENT, PREVIOUS, tag_prefix=prefix
    ).on("git", "rev-parse", "--is-shallow-repository", stdout="false\n")
    fake.on(
        "git",
        "log",
        "--first-parent",
        f"--max-count={limit + 1}",
        "--format=%H",
        CURRENT,
        "--",
        stdout=f"{CURRENT}\n{CHANGE}\n{PREVIOUS}\n",
    )
    history = SnapshotHistory.read(VERSION, tag_prefix=prefix, max_commits=limit)
    calls_after_read = list(fake.calls)

    assert history.published_commits() == [CURRENT, CHANGE]
    assert history.published_commits() == [CURRENT, CHANGE]
    assert fake.calls == calls_after_read


def test_annotated_snapshot_tags_define_the_range_but_release_tags_do_not(
    fake_execute: FakeExecuteFactory,
) -> None:
    refs = [
        f"{TAG_OBJECT} refs/tags/snapshot/v{VERSION}",
        f"{CURRENT} refs/tags/snapshot/v{VERSION}^{{}}",
        f"{'f' * 40} refs/tags/snapshot/vprevious",
        f"{PREVIOUS} refs/tags/snapshot/vprevious^{{}}",
        f"{CHANGE} refs/tags/v1.2.0",
    ]
    fake_execute(snapshot_history).on(
        "git", "rev-parse", "--is-shallow-repository", stdout="false\n"
    ).on("git", "show-ref", "--tags", "--dereference", stdout="\n".join(refs)).on(
        "git",
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{CURRENT}^{{commit}}",
        stdout=f"{CURRENT}\n",
    ).on("git", "log", stdout=f"{CURRENT}\n{CHANGE}\n{PREVIOUS}\n{OLDER}\n")

    history = SnapshotHistory.read(VERSION)

    assert history.published_commits() == [CURRENT, CHANGE]


@pytest.mark.parametrize(
    ("refs", "returncode"),
    [("", 1), (f"{CURRENT} refs/tags/v{VERSION}\n", 0)],
    ids=["no-tags", "wrong-namespace"],
)
def test_missing_publication_tag_is_refused_without_falling_back_to_head(
    fake_execute: FakeExecuteFactory, refs: str, returncode: int
) -> None:
    fake = (
        fake_execute(snapshot_history)
        .on("git", "rev-parse", "--is-shallow-repository", stdout="false\n")
        .on("git", "show-ref", stdout=refs, returncode=returncode)
    )

    with pytest.raises(
        ZepDevError, match=f"Snapshot tag snapshot/v{VERSION} is missing"
    ):
        SnapshotHistory.read(VERSION)

    assert not fake.calls_for("git", "log")


def test_tag_lookup_failure_is_not_treated_as_missing_history(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake_execute(snapshot_history).on(
        "git", "rev-parse", "--is-shallow-repository", stdout="false\n"
    ).on("git", "show-ref", returncode=128, stderr="cannot read refs")

    with pytest.raises(
        ZepDevError, match="Cannot read snapshot tags: cannot read refs"
    ):
        SnapshotHistory.read(VERSION)


def test_publication_tag_must_identify_a_commit(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake = (
        fake_execute(snapshot_history)
        .on("git", "rev-parse", "--is-shallow-repository", stdout="false\n")
        .on("git", "show-ref", stdout=f"{CURRENT} refs/tags/snapshot/v{VERSION}\n")
        .on("git", "rev-parse", "--verify", returncode=128)
    )

    with pytest.raises(ZepDevError, match="does not identify a commit"):
        SnapshotHistory.read(VERSION)

    assert not fake.calls_for("git", "log")


def test_shallow_history_is_refused_without_reading_or_fetching_commits(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake = fake_execute(snapshot_history).on(
        "git", "rev-parse", "--is-shallow-repository", stdout="true\n"
    )

    with pytest.raises(ZepDevError, match="complete Git history"):
        SnapshotHistory.read(VERSION)

    assert not fake.calls_for("git", "log")
    assert not fake.calls_for("git", "fetch")
