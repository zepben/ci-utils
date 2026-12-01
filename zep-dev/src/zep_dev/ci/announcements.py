"""Slack announcements of the pull requests a snapshot published.

The workflow runs this after the snapshot-bump commit is pushed. Both NEWS and
announcements select the publication's range from snapshot tags, independently of HEAD.
"""

from dataclasses import dataclass

from zep_dev.ci.news import (
    escape_markdown_text,
    extract_public_notes,
    validate_publication,
)
from zep_dev.ci.slack import Slack, SlackClient
from zep_dev.ci.snapshot_history import SnapshotHistory
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.github_api import GitHubAPI, PullRequest

BREAKING_CHANGES = "Breaking Changes"


@dataclass(frozen=True)
class Announcement:
    """Parent message and optional thread reply, with a label for CLI reporting."""

    label: str
    markdown: str
    thread_reply_markdown: str | None = None


@dataclass(frozen=True)
class AnnouncementDelivery:
    """Announcement content assigned to a channel, not a delivery receipt."""

    channel: str
    announcement: Announcement


def fetch_published_pull_requests(version: str, repository: str) -> list[PullRequest]:
    """Read local snapshot history and fetch merged PRs from GitHub, newest first.

    Direct pushes are skipped.
    """
    api = GitHubAPI()
    pulls: list[PullRequest] = []

    for sha in SnapshotHistory.read(version).published_commits():
        pull = api.merged_pull_request(repository, sha)
        if pull is not None:
            pulls.append(pull)

    return pulls


def _render_pull_request_line(pull: PullRequest) -> str:
    link = f"[{escape_markdown_text(pull.title)} (#{pull.number})]({pull.html_url})"
    return f"{link} by {escape_markdown_text(pull.user.login)}"


def _repository_name(repository: str) -> str:
    _, _, name = repository.partition("/")
    return name


def render_breaking_change_announcements(
    version: str, repository: str, pulls: list[PullRequest]
) -> list[Announcement]:
    """One per pull request with Breaking Changes; its Upgrade notes become the reply."""
    name = escape_markdown_text(_repository_name(repository))
    heading = f"**Breaking change in {name} {escape_markdown_text(version)}**"
    announcements = []
    for pull in pulls:
        upgrade_notes, categories = extract_public_notes(pull.body or "")
        breaking = categories.get(BREAKING_CHANGES)
        if not breaking:
            continue
        thread_reply_markdown = None
        if upgrade_notes:
            thread_reply_markdown = f"**Upgrade notes**\n\n{upgrade_notes}"

        announcements.append(
            Announcement(
                label=f"breaking change #{pull.number}",
                markdown="\n\n".join(
                    [heading, _render_pull_request_line(pull), breaking]
                ),
                thread_reply_markdown=thread_reply_markdown,
            )
        )
    return announcements


def render_backlog_update(
    version: str, repository: str, pulls: list[PullRequest]
) -> Announcement:
    """Every published pull request, with or without public notes."""
    name = escape_markdown_text(_repository_name(repository))
    heading = f"**{name} {escape_markdown_text(version)}**"
    lines = [f"- {_render_pull_request_line(pull)}" for pull in pulls]
    if not lines:
        lines = ["No merged pull requests."]
    return Announcement(
        label="backlog update", markdown="\n\n".join([heading, "\n".join(lines)])
    )


def _build_announcement_deliveries(
    version: str,
    repository: str,
    pulls: list[PullRequest],
    *,
    breaking_changes_channel: str | None,
    backlog_channel: str | None,
) -> list[AnnouncementDelivery]:
    """Prepare selected announcements in delivery order, breaking changes first."""
    deliveries: list[AnnouncementDelivery] = []
    if breaking_changes_channel:
        for announcement in render_breaking_change_announcements(
            version, repository, pulls
        ):
            deliveries.append(
                AnnouncementDelivery(breaking_changes_channel, announcement)
            )
    if backlog_channel:
        deliveries.append(
            AnnouncementDelivery(
                backlog_channel, render_backlog_update(version, repository, pulls)
            )
        )
    return deliveries


def post_announcements(
    version: str,
    repository: str,
    *,
    breaking_changes_channel: str | None = None,
    backlog_channel: str | None = None,
    dry_run: bool = False,
    slack: Slack | None = None,
) -> list[AnnouncementDelivery]:
    """Prepare all content, then post each selected kind; stop at the first failure.

    Breaking-change announcements go first, so a backlog failure cannot hide them.
    Dry runs return the prepared deliveries without requiring Slack credentials.
    """
    if not breaking_changes_channel and not backlog_channel:
        raise ZepDevError("At least one announcement channel is required")
    validate_publication(version, repository)
    pulls = fetch_published_pull_requests(version, repository)
    deliveries = _build_announcement_deliveries(
        version,
        repository,
        pulls,
        breaking_changes_channel=breaking_changes_channel,
        backlog_channel=backlog_channel,
    )
    if dry_run or not deliveries:
        return deliveries

    client = slack if slack is not None else SlackClient.from_env()
    for delivery in deliveries:
        announcement = delivery.announcement
        parent_ts = client.post_message(delivery.channel, announcement.markdown)
        if announcement.thread_reply_markdown:
            client.post_message(
                delivery.channel,
                announcement.thread_reply_markdown,
                thread_ts=parent_ts,
            )
    return deliveries
