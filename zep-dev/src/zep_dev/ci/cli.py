"""Command-line entrypoints for repository CI operations."""

import click

from zep_dev.ci.announcements import post_announcements
from zep_dev.ci.news import update_news
from zep_dev.ci.slack import SlackClient


@click.group("ci", help="Repository CI utilities")
def ci() -> None:
    pass


@ci.command("news")
@click.option("--version", required=True, help="Snapshot version just published.")
@click.option("--repository", required=True, help="GitHub repository as owner/name.")
@click.option(
    "--dry-run",
    is_flag=True,
)
def news(version: str, repository: str, dry_run: bool) -> None:
    """Add public pull request notes to NEWS before the snapshot-bump commit."""
    result = update_news(version, repository, dry_run=dry_run)
    if result is None:
        click.echo("No NEWS.md in this repository: news is off.")
        return
    if dry_run:
        click.echo(result.content, nl=False)
    click.echo(result.summary, err=dry_run)


@ci.command("announce")
@click.option("--version", required=True, help="Snapshot version just published.")
@click.option("--repository", required=True, help="GitHub repository as owner/name.")
@click.option(
    "--breaking-changes-channel",
    help="Slack channel ID for breaking-change announcements; omit or leave empty to post none.",
)
@click.option(
    "--backlog-channel",
    help="Slack channel ID for the backlog update; omit or leave empty to post none.",
)
@click.option("--dry-run", is_flag=True, help="Print the messages without posting.")
def announce(
    version: str,
    repository: str,
    breaking_changes_channel: str | None,
    backlog_channel: str | None,
    dry_run: bool,
) -> None:
    """Announce the pull requests a snapshot published, after its bump commit."""
    deliveries = post_announcements(
        version,
        repository,
        breaking_changes_channel=breaking_changes_channel,
        backlog_channel=backlog_channel,
        dry_run=dry_run,
    )
    if not deliveries:
        click.echo("Nothing to announce.")
    for delivery in deliveries:
        announcement = delivery.announcement
        if dry_run:
            click.echo(f"--- {announcement.label} to {delivery.channel}")
            click.echo(announcement.markdown)
            if announcement.thread_reply_markdown:
                click.echo(f"--- thread reply to {announcement.label}")
                click.echo(announcement.thread_reply_markdown)
        else:
            click.echo(f"Posted {announcement.label} to {delivery.channel}")


@ci.command("slack-message")
@click.option("--channel", required=True, help="Slack channel ID.")
@click.option("--text", required=True, help="Message text in Markdown.")
def slack_message(channel: str, text: str) -> None:
    """Post a Markdown message to a Slack channel with SLACK_BOT_TOKEN."""
    SlackClient.from_env().post_message(channel, text)
    click.echo(f"Posted to {channel}")
