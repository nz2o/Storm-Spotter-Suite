"""Slack bot transport: tolerance for just-uploaded map images (invalid_blocks)."""

import pytest
from slack_sdk.errors import SlackApiError

from apps.slack.delivery import DeliveryError, SlackBot

IMAGE = {"type": "image", "slack_file": {"id": "F1"}, "alt_text": "map"}
TEXT = {"type": "section", "text": {"type": "mrkdwn", "text": "⌛ *EXPIRED*"}}


class FakeResponse(dict):
    status_code = 200
    headers = {}


def slack_error(code):
    return SlackApiError(code, FakeResponse(ok=False, error=code))


class FlakyClient:
    """Rejects image blocks `failures` times (or forever), records what was sent."""

    def __init__(self, failures):
        self.failures, self.sent = failures, []

    def _call(self, **kwargs):
        self.sent.append(kwargs)
        has_image = any(b.get("type") == "image" for b in kwargs.get("blocks", []))
        if has_image and (self.failures is None or self.failures > 0):
            if self.failures:
                self.failures -= 1
            raise slack_error("invalid_blocks")
        return {"channel": kwargs["channel"], "ts": "1.000001", "ok": True}

    chat_update = _call
    chat_postMessage = _call


def bot(client):
    return SlackBot("xoxb-test", client=client, sleep=lambda seconds: None)


@pytest.mark.parametrize("method", ["update", "post"])
def test_retries_until_the_image_is_ready(method):
    client = FlakyClient(failures=2)
    if method == "update":
        bot(client).update("C1", "1.0", "t", [TEXT, IMAGE])
    else:
        bot(client).post("C1", "t", [TEXT, IMAGE])
    assert len(client.sent) == 3
    assert IMAGE in client.sent[-1]["blocks"]  # image kept once Slack accepted it


def test_update_falls_back_to_no_image_rather_than_losing_the_edit():
    client = FlakyClient(failures=None)  # image never accepted
    bot(client).update("C1", "1.0", "EXPIRED: …", [TEXT, IMAGE])
    assert client.sent[-1]["blocks"] == [TEXT]  # edit delivered without the map
    assert len(client.sent) == 5  # 4 tries with the image, then 1 without


def test_other_errors_are_raised():
    class Broken:
        def chat_update(self, **kwargs):
            raise slack_error("message_not_found")

    with pytest.raises(DeliveryError, match="message_not_found"):
        bot(Broken()).update("C1", "1.0", "t", [TEXT, IMAGE])
