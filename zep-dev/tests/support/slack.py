"""Recording Slack fake for announcement and CLI tests."""

from dataclasses import dataclass

from zep_dev.errors import ZepDevError


@dataclass(frozen=True)
class SlackCall:
    channel: str
    markdown: str
    thread_ts: str | None


class FakeSlack:
    def __init__(self) -> None:
        self.calls: list[SlackCall] = []
        self.error: ZepDevError | None = None

    def post_message(
        self, channel: str, markdown: str, *, thread_ts: str | None = None
    ) -> str:
        self.calls.append(SlackCall(channel, markdown, thread_ts))
        if self.error is not None:
            raise self.error
        return f"ts-{len(self.calls)}"
