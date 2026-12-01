"""Configure publication tags on the shared command fake without running Git."""

from tests.support.execution import FakeExecute


def snapshot_tags(
    fake: FakeExecute,
    version: str,
    current: str,
    previous: str | None = None,
    *,
    tag_prefix: str = "snapshot/v",
) -> FakeExecute:
    refs = f"{current} refs/tags/{tag_prefix}{version}\n"
    if previous is not None:
        refs += f"{previous} refs/tags/{tag_prefix}previous\n"
    return fake.on("git", "show-ref", "--tags", "--dereference", stdout=refs).on(
        "git",
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{current}^{{commit}}",
        stdout=f"{current}\n",
    )
