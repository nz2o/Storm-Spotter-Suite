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


SLACK_HOST = "slack.com"


def _record(outcome, retry_after=None, detail=""):
    from apps.core import upstream

    upstream.record(SLACK_HOST, outcome, retry_after=retry_after, detail=detail)


def _raise(exc):
    response = getattr(exc, "response", None)
    if response is not None and response.status_code == 429:
        retry = int(response.headers.get("Retry-After", "5"))
        _record("rate_limited", retry_after=retry, detail="Slack Web API")
        raise DeliveryError("Slack rate limited", retry_after=retry) from exc
    _record(
        "client_error" if response is not None and response.status_code < 500 else "server_error"
    )
    error = response.get("error") if response is not None else str(exc)
    raise DeliveryError(f"Slack API error: {error}") from exc


def _without_card(kwargs):
    """A card's blocks sent as an ordinary message (no attachment), or None if it wasn't a
    card."""
    attachments = kwargs.get("attachments") or []
    if not attachments or not attachments[0].get("blocks"):
        return None
    inner = [b for b in attachments[0]["blocks"] if b.get("type") != "header"]
    title = attachments[0].get("fallback") or kwargs.get("text") or ""
    lead = kwargs.get("text") or ""
    head = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}}]
    if lead:
        head.insert(0, {"type": "section", "text": {"type": "mrkdwn", "text": lead}})
    out = {**kwargs, "text": title, "blocks": head + inner}
    if "ts" in kwargs:
        out["attachments"] = []
    else:
        out.pop("attachments", None)
    return out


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
        return self.upload_file(png, "map.png", title)

    def upload_file(self, content, filename, title):
        """Upload privately (no channel); returns the file id for an image block, or None."""
        try:
            response = self.client.files_upload_v2(content=content, filename=filename, title=title)
            return response["file"]["id"]
        except SlackApiError as exc:
            logger.warning("Upload of %s failed: %s", filename, exc)
            return None

    def delete_file(self, file_id):
        """files.delete for a file the bot uploaded; one that's already gone is fine."""
        try:
            self.client.files_delete(file=file_id)
        except SlackApiError as exc:
            if exc.response.get("error") not in ("file_not_found", "file_deleted"):
                logger.warning("Couldn't delete Slack file %s: %s", file_id, exc)

    def _send_blocks(self, method, kwargs, plain=None):
        """Call chat.postMessage / chat.update, tolerating a just-uploaded map image.

        Slack answers invalid_blocks while an image uploaded moments ago (files_upload_v2) is
        still being processed. Retry with backoff; if it still fails, send the message
        without image blocks, so an EXPIRED/CANCELLED/UPDATED notice is never lost over a
        map. Other errors are raised as DeliveryError.
        """
        for delay in (*self.IMAGE_RETRY_DELAYS, None):
            try:
                return method(**kwargs)
            except SlackApiError as exc:
                from .cards import strip_images

                bad = exc.response.get("error") in ("invalid_blocks", "invalid_attachments")
                if not bad or not (kwargs.get("blocks") or kwargs.get("attachments")):
                    _raise(exc)
                if plain is not None:
                    # Slack may not take a markdown table inside the card: the list instead
                    # (then the usual image retries, on that).
                    logger.info("Slack refused the card's table; using the list")
                    kwargs, plain = {**kwargs, "attachments": plain}, None
                    continue
                if delay is not None:
                    self._sleep(delay)
                    continue
                stripped = strip_images(kwargs)
                if stripped is not None:
                    logger.warning("Slack rejected blocks with the map image; sending without it")
                    try:
                        return method(**stripped)
                    except SlackApiError as retry_exc:
                        exc = retry_exc
                        if exc.response.get("error") not in (
                            "invalid_blocks",
                            "invalid_attachments",
                        ):
                            _raise(exc)
                plain = _without_card(stripped or kwargs)
                if plain is None:
                    _raise(exc)
                # The card itself was refused: the same blocks without the coloured bar, so
                # the alert still goes out.
                logger.warning("Slack refused the alert card; sending it without the colour bar")
                try:
                    return method(**plain)
                except SlackApiError as last_exc:
                    _raise(last_exc)

    IMAGE_RETRY_DELAYS = (1, 2, 4)

    def post(self, channel, text, blocks, thread_ts=None, reply_broadcast=False):
        from .cards import to_message

        kwargs = {"channel": channel, "unfurl_links": False}
        message = to_message(text, blocks)
        plain = message.pop("_plain", None)
        kwargs.update({k: v for k, v in message.items() if v})
        if thread_ts:
            kwargs.update(thread_ts=thread_ts, reply_broadcast=reply_broadcast)
        response = self._send_blocks(self.client.chat_postMessage, kwargs, plain)
        _record("ok")
        return Posted(channel_id=response["channel"], ts=response["ts"])

    def update(self, channel, ts, text, blocks):
        from .cards import to_message

        message = to_message(text, blocks)
        plain = message.pop("_plain", None)
        kwargs = {"channel": channel, "ts": ts, "text": message["text"]}
        if "attachments" in message:
            # A card: its blocks move into the coloured attachment (an empty list clears
            # the blocks of a post made before the layout changed).
            kwargs.update(blocks=[], attachments=message["attachments"])
        elif blocks:
            kwargs["blocks"] = blocks
            kwargs["attachments"] = []  # back to Classic: drop an earlier card's attachment
        self._send_blocks(self.client.chat_update, kwargs, plain)
        _record("ok")

    def delete(self, channel, ts):
        """chat.delete; a message that's already gone counts as deleted."""
        try:
            self.client.chat_delete(channel=channel, ts=ts)
        except SlackApiError as exc:
            if exc.response.get("error") == "message_not_found":
                return
            _raise(exc)
        _record("ok")


class Webhook:
    def __init__(self, url, client=None):
        self.client = client or WebhookClient(url)

    def post(self, text, blocks):
        from .cards import to_message

        message = to_message(text, blocks)
        if message.get("_plain"):  # a webhook can't retry: the list, which Slack surely takes
            message["attachments"] = message["_plain"]
        message = {k: v for k, v in message.items() if v and k != "_plain"}
        response = self.client.send(**message, unfurl_links=False)
        if response.status_code == 429:
            retry = int(response.headers.get("Retry-After", "5"))
            _record("rate_limited", retry_after=retry, detail="Slack webhook")
            raise DeliveryError("Slack rate limited", retry_after=retry)
        from apps.core import upstream

        _record(upstream.outcome_for_status(response.status_code))
        if response.status_code != 200:
            raise DeliveryError(f"Webhook HTTP {response.status_code}: {response.body}")
