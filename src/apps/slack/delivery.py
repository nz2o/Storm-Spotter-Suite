"""Slack transport: bot token (Web API) or incoming webhook. No business logic here."""

import logging
import time
from dataclasses import dataclass

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.webhook import WebhookClient

logger = logging.getLogger(__name__)


class DeliveryError(Exception):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Posted:
    channel_id: str
    ts: str


def _raise(exc):
    response = getattr(exc, "response", None)
    if response is not None and response.status_code == 429:
        retry = int(response.headers.get("Retry-After", "5"))
        raise DeliveryError("Slack rate limited", retry_after=retry) from exc
    error = response.get("error") if response is not None else str(exc)
    raise DeliveryError(f"Slack API error: {error}") from exc


class SlackBot:
    def __init__(self, token, client=None, sleep=time.sleep):
        self.client = client or WebClient(token=token)
        self._sleep = sleep

    def auth_test(self):
        try:
            return self.client.auth_test().data
        except SlackApiError as exc:
            _raise(exc)

    def upload_png(self, png, title):
        """Upload privately (no channel) so the image can be referenced from blocks."""
        try:
            response = self.client.files_upload_v2(content=png, filename="map.png", title=title)
            return response["file"]["id"]
        except SlackApiError as exc:
            logger.warning("Map upload failed: %s", exc)
            return None

    def post(self, channel, text, blocks, thread_ts=None, reply_broadcast=False):
        kwargs = {"channel": channel, "text": text, "unfurl_links": False}
        if blocks:
            kwargs["blocks"] = blocks
        if thread_ts:
            kwargs.update(thread_ts=thread_ts, reply_broadcast=reply_broadcast)
        for attempt in range(2):
            try:
                response = self.client.chat_postMessage(**kwargs)
                return Posted(channel_id=response["channel"], ts=response["ts"])
            except SlackApiError as exc:
                # A just-uploaded image can take a moment to become usable in blocks.
                if exc.response.get("error") == "invalid_blocks" and attempt == 0:
                    self._sleep(2)
                    continue
                _raise(exc)

    def update(self, channel, ts, text, blocks):
        try:
            self.client.chat_update(channel=channel, ts=ts, text=text, blocks=blocks)
        except SlackApiError as exc:
            _raise(exc)


class Webhook:
    def __init__(self, url, client=None):
        self.client = client or WebhookClient(url)

    def post(self, text, blocks):
        response = self.client.send(text=text, blocks=blocks, unfurl_links=False)
        if response.status_code == 429:
            raise DeliveryError(
                "Slack rate limited", retry_after=int(response.headers.get("Retry-After", "5"))
            )
        if response.status_code != 200:
            raise DeliveryError(f"Webhook HTTP {response.status_code}: {response.body}")
