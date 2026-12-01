import pytest
from click.testing import CliRunner, Result
from tests.support.execution import FakeExecuteFactory
from tests.support.slack import FakeSlack
from tests.support.snapshot_history import snapshot_tags

from zep_dev.ci import announcements, snapshot_history
from zep_dev.ci.slack import SlackClient
from zep_dev.cli import cli
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.github_api import GitHubAPI, PullRequest, User

VERSION = "2.1.0b9"
REPOSITORY = "zepben/hosting-capacity-service"
BREAKING_BODY = """# Upgrade notes

Set `sizingLookaheadYears` in the candidate generation config.

# Change log entries

### Breaking Changes
Severity: Minor

Description: Added sizingLookaheadYears.

### Fixes
* None.
"""
NOTES_ONLY_BODY = "# Upgrade notes\n\nRebuild the index.\n"


def pull(number: int, body: str, title: str = "Change") -> PullRequest:
    return PullRequest(
        number=number,
        user=User(login="clydeu"),
        title=title,
        html_url=f"https://github.com/{REPOSITORY}/pull/{number}",
        body=body,
        merged_at="2026-11-18T00:00:00Z",
        merge_commit_sha=f"{number:040x}",
    )


def test_only_pull_requests_with_breaking_changes_are_announced_as_breaking() -> None:
    placeholder = "# Change log entries\n\n### Breaking Changes\n* None.\n"
    pulls = [pull(1, BREAKING_BODY), pull(2, NOTES_ONLY_BODY), pull(3, placeholder)]

    messages = announcements.render_breaking_change_announcements(
        VERSION, REPOSITORY, pulls
    )

    [message] = messages
    assert message.label == "breaking change #1"
    assert message.markdown == (
        "**Breaking change in hosting-capacity-service 2.1.0b9**\n\n"
        f"[Change (#1)](https://github.com/{REPOSITORY}/pull/1) by clydeu\n\n"
        "Severity: Minor\n\nDescription: Added sizingLookaheadYears."
    )


def test_upgrade_notes_become_the_thread_reply_of_their_breaking_change() -> None:
    _, _, change_log = BREAKING_BODY.partition("# Change log entries")
    pulls = [pull(1, BREAKING_BODY), pull(2, f"# Change log entries{change_log}")]

    with_notes, without_notes = announcements.render_breaking_change_announcements(
        VERSION, REPOSITORY, pulls
    )

    assert with_notes.thread_reply_markdown == (
        "**Upgrade notes**\n\n"
        "Set `sizingLookaheadYears` in the candidate generation config."
    )
    assert without_notes.thread_reply_markdown is None


def test_titles_are_shown_literally_rather_than_as_markdown() -> None:
    update = announcements.render_backlog_update(
        VERSION, REPOSITORY, [pull(5, "", title="Use *args in [config]_v2")]
    )

    assert r"[Use \*args in \[config\]\_v2 (#5)]" in update.markdown


def test_backlog_update_lists_every_published_pull_request() -> None:
    pulls = [pull(2, ""), pull(1, BREAKING_BODY)]

    update = announcements.render_backlog_update(VERSION, REPOSITORY, pulls)

    assert update.markdown == (
        "**hosting-capacity-service 2.1.0b9**\n\n"
        f"- [Change (#2)](https://github.com/{REPOSITORY}/pull/2) by clydeu\n"
        f"- [Change (#1)](https://github.com/{REPOSITORY}/pull/1) by clydeu"
    )


def test_backlog_update_without_pull_requests_says_so() -> None:
    update = announcements.render_backlog_update(VERSION, REPOSITORY, [])

    assert update.markdown.endswith("No merged pull requests.")


def test_fetch_published_pull_requests_skip_direct_pushes_and_keep_newest_first_order(
    fake_execute: FakeExecuteFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest = pull(3, BREAKING_BODY)
    oldest = pull(1, NOTES_ONLY_BODY)
    newest_sha = f"{3:040x}"
    direct_push_sha = f"{2:040x}"
    oldest_sha = f"{1:040x}"
    commits = [newest_sha, direct_push_sha, oldest_sha]
    previous = "c" * 40
    snapshot_tags(fake_execute(snapshot_history), VERSION, newest_sha, previous).on(
        "git", "rev-parse", "--is-shallow-repository", stdout="false\n"
    ).on("git", "log", stdout="\n".join([*commits, previous]))
    pulls = {newest_sha: newest, direct_push_sha: None, oldest_sha: oldest}
    lookups = []

    def merged_pull_request(
        self: GitHubAPI, repository: str, sha: str
    ) -> PullRequest | None:
        lookups.append((repository, sha))
        return pulls[sha]

    monkeypatch.setattr(GitHubAPI, "merged_pull_request", merged_pull_request)

    assert announcements.fetch_published_pull_requests(VERSION, REPOSITORY) == [
        newest,
        oldest,
    ]
    assert lookups == [(REPOSITORY, sha) for sha in commits]


@pytest.fixture
def published_pulls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        announcements,
        "fetch_published_pull_requests",
        lambda version, repository: [pull(1, BREAKING_BODY), pull(2, NOTES_ONLY_BODY)],
    )


@pytest.fixture
def cli_slack(fake_slack: FakeSlack, monkeypatch: pytest.MonkeyPatch) -> FakeSlack:
    monkeypatch.setattr(SlackClient, "from_env", lambda: fake_slack)
    return fake_slack


@pytest.mark.parametrize(
    ("breaking_changes_channel", "backlog_channel", "expected"),
    [
        (None, "CBACKLOG", [("CBACKLOG", "backlog update")]),
        ("CBREAKING", None, [("CBREAKING", "breaking change #1")]),
        (
            "CBREAKING",
            "CBACKLOG",
            [("CBREAKING", "breaking change #1"), ("CBACKLOG", "backlog update")],
        ),
    ],
    ids=["backlog-only", "breaking-changes-only", "breaking-changes-first"],
)
def test_only_selected_announcements_are_prepared_with_breaking_changes_first(
    breaking_changes_channel: str | None,
    backlog_channel: str | None,
    expected: list[tuple[str, str]],
) -> None:
    deliveries = announcements._build_announcement_deliveries(
        VERSION,
        REPOSITORY,
        [pull(1, BREAKING_BODY), pull(2, NOTES_ONLY_BODY)],
        breaking_changes_channel=breaking_changes_channel,
        backlog_channel=backlog_channel,
    )

    assert [
        (delivery.channel, delivery.announcement.label) for delivery in deliveries
    ] == expected


def test_breaking_changes_are_posted_first_with_upgrade_notes_in_their_own_threads(
    fake_slack: FakeSlack,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index_change = """# Upgrade notes

Rebuild the index.

# Change log entries

### Breaking Changes
The index format changed.
"""
    pulls = [
        pull(1, BREAKING_BODY, title="Change sizing"),
        pull(2, index_change, title="Change index"),
    ]
    monkeypatch.setattr(
        announcements,
        "fetch_published_pull_requests",
        lambda version, repository: pulls,
    )

    announcements.post_announcements(
        VERSION,
        REPOSITORY,
        breaking_changes_channel="CBREAKING",
        backlog_channel="CBACKLOG",
        slack=fake_slack,
    )

    assert [(call.channel, call.thread_ts) for call in fake_slack.calls] == [
        ("CBREAKING", None),
        ("CBREAKING", "ts-1"),
        ("CBREAKING", None),
        ("CBREAKING", "ts-3"),
        ("CBACKLOG", None),
    ]
    sizing, sizing_reply, index, index_reply, backlog = fake_slack.calls
    assert "Change sizing (#1)" in sizing.markdown
    assert sizing_reply.markdown == (
        "**Upgrade notes**\n\n"
        "Set `sizingLookaheadYears` in the candidate generation config."
    )
    assert "Change index (#2)" in index.markdown
    assert index_reply.markdown == "**Upgrade notes**\n\nRebuild the index."
    assert "Change sizing (#1)" in backlog.markdown
    assert "Change index (#2)" in backlog.markdown


def test_a_failed_post_stops_later_posts(
    fake_slack: FakeSlack, published_pulls: None
) -> None:
    fake_slack.error = ZepDevError("not_in_channel")

    with pytest.raises(ZepDevError, match="not_in_channel"):
        announcements.post_announcements(
            VERSION,
            REPOSITORY,
            breaking_changes_channel="CBREAKING",
            backlog_channel="CBACKLOG",
            slack=fake_slack,
        )
    assert [call.channel for call in fake_slack.calls] == ["CBREAKING"]


def test_a_failed_thread_reply_stops_later_announcements(
    fake_slack: FakeSlack,
    published_pulls: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    post_message = fake_slack.post_message

    def fail_reply(channel: str, markdown: str, *, thread_ts: str | None = None) -> str:
        if thread_ts is not None:
            fake_slack.error = ZepDevError("thread reply rejected")
        return post_message(channel, markdown, thread_ts=thread_ts)

    monkeypatch.setattr(fake_slack, "post_message", fail_reply)

    with pytest.raises(ZepDevError, match="thread reply rejected"):
        announcements.post_announcements(
            VERSION,
            REPOSITORY,
            breaking_changes_channel="CBREAKING",
            backlog_channel="CBACKLOG",
            slack=fake_slack,
        )

    assert [(call.channel, call.thread_ts) for call in fake_slack.calls] == [
        ("CBREAKING", None),
        ("CBREAKING", "ts-1"),
    ]


def test_all_announcements_are_prepared_before_any_are_posted(
    fake_slack: FakeSlack,
    published_pulls: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_render(
        version: str, repository: str, pulls: list[PullRequest]
    ) -> announcements.Announcement:
        raise ValueError("cannot render backlog")

    monkeypatch.setattr(announcements, "render_backlog_update", fail_render)

    with pytest.raises(ValueError, match="cannot render backlog"):
        announcements.post_announcements(
            VERSION,
            REPOSITORY,
            breaking_changes_channel="CBREAKING",
            backlog_channel="CBACKLOG",
            slack=fake_slack,
        )

    assert fake_slack.calls == []


def test_announcing_without_a_channel_is_refused_before_reading_history(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake = fake_execute(snapshot_history)

    with pytest.raises(
        ZepDevError, match="At least one announcement channel is required"
    ):
        announcements.post_announcements(VERSION, REPOSITORY)
    assert fake.calls == []


def invoke_announce(*options: str) -> Result:
    return CliRunner().invoke(
        cli,
        ["ci", "announce", "--version", VERSION, "--repository", REPOSITORY, *options],
    )


def test_dry_run_prints_every_message_and_posts_nothing(
    cli_slack: FakeSlack, published_pulls: None, cli_environment: None
) -> None:
    result = invoke_announce(
        "--breaking-changes-channel",
        "CBREAKING",
        "--backlog-channel",
        "CBACKLOG",
        "--dry-run",
    )

    assert result.exit_code == 0, result.output
    assert cli_slack.calls == []
    assert "--- breaking change #1 to CBREAKING" in result.stdout
    assert "--- thread reply to breaking change #1" in result.stdout
    assert "--- backlog update to CBACKLOG" in result.stdout
    assert "Description: Added sizingLookaheadYears." in result.stdout
    assert (
        "Set `sizingLookaheadYears` in the candidate generation config."
        in result.stdout
    )
    assert "- [Change (#1)]" in result.stdout
    assert "- [Change (#2)]" in result.stdout


def test_empty_channel_is_ignored_and_selected_post_is_reported(
    cli_slack: FakeSlack, published_pulls: None, cli_environment: None
) -> None:
    result = invoke_announce(
        "--breaking-changes-channel", "", "--backlog-channel", "CBACKLOG"
    )

    assert result.exit_code == 0, result.output
    assert result.stdout == "Posted backlog update to CBACKLOG\n"
    [call] = cli_slack.calls
    assert call.channel == "CBACKLOG"


def test_a_failed_post_exits_nonzero_with_slacks_error(
    cli_slack: FakeSlack, published_pulls: None, cli_environment: None
) -> None:
    cli_slack.error = ZepDevError(
        "Slack rejected the message to CBACKLOG: not_in_channel"
    )
    result = invoke_announce("--backlog-channel", "CBACKLOG")

    assert result.exit_code == 1
    assert "CBACKLOG: not_in_channel" in result.stderr


def test_dry_run_does_not_require_a_slack_token(
    published_pulls: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)

    posts = announcements.post_announcements(
        VERSION, REPOSITORY, backlog_channel="CBACKLOG", dry_run=True
    )

    assert len(posts) == 1


def test_no_breaking_changes_does_not_require_a_slack_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.setattr(
        announcements,
        "fetch_published_pull_requests",
        lambda version, repository: [pull(2, NOTES_ONLY_BODY)],
    )

    posts = announcements.post_announcements(
        VERSION, REPOSITORY, breaking_changes_channel="CBREAKING"
    )

    assert posts == []


def test_generic_slack_command_posts_through_the_client(
    cli_slack: FakeSlack, cli_environment: None
) -> None:
    result = CliRunner().invoke(
        cli, ["ci", "slack-message", "--channel", "CBACKLOG", "--text", "**Hello**"]
    )

    assert result.exit_code == 0, result.output
    assert result.stdout == "Posted to CBACKLOG\n"
    [call] = cli_slack.calls
    assert (call.channel, call.markdown, call.thread_ts) == (
        "CBACKLOG",
        "**Hello**",
        None,
    )
