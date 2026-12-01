"""Slack messages posted by a bot token with chat.postMessage.

https://docs.slack.dev/reference/methods/chat.postMessage
"""

import os
from typing import Protocol, Self

import requests

from zep_dev.errors import ZepDevError

SLACK_API = "https://slack.com/api"


class Slack(Protocol):
    def post_message(
        self, channel: str, markdown: str, *, thread_ts: str | None = None
    ) -> str:
        """Post a message and return its Slack timestamp."""
        ...


class SlackClient:
    """An authenticated Slack client using chat.postMessage."""

    def __init__(self, token: str) -> None:
        self._token = token

    @classmethod
    def from_env(cls) -> Self:
        token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
        if not token:
            raise ZepDevError("SLACK_BOT_TOKEN is required to post Slack messages")
        return cls(token)

    def post_message(
        self, channel: str, markdown: str, *, thread_ts: str | None = None
    ) -> str:
        """Post Markdown to a channel ID and return the message's ts.

        Slack reports most failures as HTTP 200 with ok false, so the body decides.
        """
        payload: dict[str, object] = {
            "channel": channel,
            "markdown_text": markdown,
            "unfurl_links": False,
            "unfurl_media": False,
        }
        if thread_ts is not None:
            payload["thread_ts"] = thread_ts
        try:
            response = requests.post(
                f"{SLACK_API}/chat.postMessage",
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
                json=payload,
                timeout=20,
            )
        except requests.RequestException as request_error:
            raise ZepDevError(
                f"Slack request failed posting to {channel}: {request_error}"
            ) from request_error
        if not response.ok:
            raise ZepDevError(f"Slack HTTP {response.status_code} posting to {channel}")
        result = response.json()
        if not result.get("ok"):
            error = result.get("error", "unknown error")
            raise ZepDevError(f"Slack rejected the message to {channel}: {error}")
        return str(result["ts"])
