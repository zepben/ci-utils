import json

import pytest
import requests

from zep_dev.ci import slack
from zep_dev.errors import ZepDevError


def slack_response(body: dict[str, object], status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


@pytest.fixture
def requests_seen(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    seen: list[dict[str, object]] = []

    def post(url: str, **kwargs: object) -> requests.Response:
        seen.append({"url": url, **kwargs})
        return slack_response({"ok": True, "ts": "1700000000.000100"})

    monkeypatch.setattr(requests, "post", post)
    return seen


def test_message_is_posted_as_markdown_to_the_channel_with_the_bot_token(
    requests_seen: list[dict[str, object]],
) -> None:
    ts = slack.SlackClient("xoxb-test").post_message("C0123ABCD", "**Hello**")

    assert ts == "1700000000.000100"
    [request] = requests_seen
    assert request["url"] == "https://slack.com/api/chat.postMessage"
    assert request["headers"] == {
        "Authorization": "Bearer xoxb-test",
        "Content-Type": "application/json; charset=utf-8",
    }
    assert request["json"] == {
        "channel": "C0123ABCD",
        "markdown_text": "**Hello**",
        "unfurl_links": False,
        "unfurl_media": False,
    }


def test_thread_reply_names_its_parent_message(
    requests_seen: list[dict[str, object]],
) -> None:
    slack.SlackClient("xoxb-test").post_message(
        "C0123ABCD", "Reply", thread_ts="1700000000.000100"
    )

    [request] = requests_seen
    payload = request["json"]
    assert isinstance(payload, dict)
    assert payload["thread_ts"] == "1700000000.000100"


def test_rejection_reported_in_a_successful_http_response_is_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        requests,
        "post",
        lambda url, **kwargs: slack_response({"ok": False, "error": "not_in_channel"}),
    )

    with pytest.raises(ZepDevError, match="C0123ABCD: not_in_channel"):
        slack.SlackClient("xoxb-test").post_message("C0123ABCD", "Hello")


def test_http_failure_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        requests, "post", lambda url, **kwargs: slack_response({}, status=500)
    )

    with pytest.raises(ZepDevError, match="HTTP 500"):
        slack.SlackClient("xoxb-test").post_message("C0123ABCD", "Hello")


@pytest.mark.parametrize(
    "error",
    [requests.Timeout("timed out"), requests.ConnectionError("connection refused")],
    ids=["timeout", "connection-error"],
)
def test_transport_failure_is_reported_with_the_channel_and_preserves_the_cause(
    monkeypatch: pytest.MonkeyPatch, error: requests.RequestException
) -> None:
    attempts = []

    def post(url: str, **kwargs: object) -> requests.Response:
        attempts.append(url)
        raise error

    monkeypatch.setattr(requests, "post", post)

    with pytest.raises(
        ZepDevError, match="Slack request failed posting to C0123ABCD"
    ) as caught:
        slack.SlackClient("xoxb-test").post_message("C0123ABCD", "Hello")

    assert caught.value.__cause__ is error
    assert str(error) in str(caught.value)
    assert attempts == ["https://slack.com/api/chat.postMessage"]


def test_missing_bot_token_is_refused_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)

    def unexpected_post(url: str, **kwargs: object) -> None:
        pytest.fail("no request may be sent without a token")

    monkeypatch.setattr(requests, "post", unexpected_post)

    with pytest.raises(ZepDevError, match="SLACK_BOT_TOKEN"):
        slack.SlackClient.from_env()


def test_client_retains_the_token_read_from_the_environment(
    requests_seen: list[dict[str, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "  first-token  ")
    client = slack.SlackClient.from_env()
    monkeypatch.setenv("SLACK_BOT_TOKEN", "another-token")

    client.post_message("C0123ABCD", "Hello")

    [request] = requests_seen
    headers = request["headers"]
    assert isinstance(headers, dict)
    assert headers["Authorization"] == "Bearer first-token"
