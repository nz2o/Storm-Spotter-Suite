"""What to post for an alert change in one stream. Pure: no I/O, easy to test."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class Action(StrEnum):
    NEW = "new"
    UPDATED = "updated"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    MANUAL = "manual"  # forced initial post ("Post all active now")
    REFRESH = "refresh"  # same message from the other feed: edit the post, no reply
    SKIP = "skip"


@dataclass(frozen=True)
class AlertRelayContext:
    stream_enabled: bool
    event_type_allowed: bool
    baseline_at: datetime | None
    alert_status: str  # "active" | "cancelled" | "expired", after this change
    version_sent_at: datetime
    content_sha256: str
    posted_before: bool  # a NEW/MANUAL post exists for this alert in this stream
    last_posted_action: str | None
    last_posted_sha256: str | None
    expiring: bool = False  # from the expiry sweep
    force: bool = False  # "Post all active now"
    # This version is the other feed's copy (NWWS-OI / API) of a message already posted.
    twin_posted: bool = False


CLOSED = {Action.CANCELLED.value, Action.EXPIRED.value}


def decide(ctx: AlertRelayContext) -> Action:
    if not ctx.stream_enabled or not ctx.event_type_allowed:
        return Action.SKIP

    if not ctx.posted_before:
        if ctx.alert_status != "active" or ctx.expiring:
            return Action.SKIP  # never announce the end of something never announced
        if ctx.force:
            return Action.MANUAL
        if ctx.baseline_at is not None and ctx.version_sent_at <= ctx.baseline_at:
            return Action.SKIP  # baselined: was already active when the stream started
        return Action.NEW

    if ctx.force or ctx.last_posted_action in CLOSED:
        return Action.SKIP
    if ctx.expiring or ctx.alert_status == "expired":
        return Action.EXPIRED
    if ctx.alert_status == "cancelled":
        return Action.CANCELLED
    if ctx.content_sha256 == ctx.last_posted_sha256:
        return Action.SKIP
    if ctx.twin_posted:
        return Action.REFRESH
    return Action.UPDATED
