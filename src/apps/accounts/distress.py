"""Distress calls (FR-163 to FR-166; owner request 2026-12-13).

A signed-in, approved person raises **PAN-PAN** (urgent: they need help, no immediate danger
to life) or **MAYDAY** (grave and imminent danger to life) from the top bar, with an optional
reason. While it's open:

- they're on the map with an emergency marker above every other layer, at their live
  position (following it while live tracking is on, whatever the site's record mode), else
  their Home place or ZIP centre (FR-164);
- it's posted to Slack (Config → People → Distress calls: a bot channel, with updates and
  the closing in its thread; or a webhook, as separate messages), FR-165;
- they can send updates; they close it with a reason (FR-166). An administrator can close
  one for them (e.g. their phone died), with a reason. Every call is kept as a record.

Who sees the marker: Config chooses everyone signed in and approved (default) or only
responders (net control, public safety, administrators). The person always sees their own.
"""

import logging

from django.db import transaction
from django.utils import timezone

from apps.core.models import SiteSetting

from .models import DistressCall

logger = logging.getLogger(__name__)

KEY = "distress.settings"
DEFAULTS = {
    "enabled": True,
    "visibility": "approved",  # approved | responders
    "slack_channel": "",
    "webhook_encrypted": "",
    "update_minutes": 5,  # Slack position updates at most this often…
    "update_metres": 500,  # …and only after moving this far
}
VISIBILITY_CHOICES = [
    ("approved", "Everyone signed in and approved"),
    ("responders", "Only net control, public safety and administrators"),
]
UPDATE_MINUTES = [2, 5, 10, 15]
UPDATE_METRES = [100, 250, 500, 1000]
RESPONDER_GROUPS = {"net_control", "public_safety", "administrator"}
TEXTS = {
    "pan": "PAN-PAN: urgent. I need help, but there's no immediate danger to life (for "
    "example: vehicle disabled or stranded in the storm's path, someone hurt but not "
    "badly, cut off by flooding or debris).",
    "mayday": "MAYDAY: grave and imminent danger to life. I need help now.",
}


class DistressProblem(ValueError):
    """Shown to the person."""


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    value["enabled"] = bool(value["enabled"])
    if value["visibility"] not in dict(VISIBILITY_CHOICES):
        value["visibility"] = DEFAULTS["visibility"]
    if value["update_minutes"] not in UPDATE_MINUTES:
        value["update_minutes"] = DEFAULTS["update_minutes"]
    if value["update_metres"] not in UPDATE_METRES:
        value["update_metres"] = DEFAULTS["update_metres"]
    value["slack_channel"] = str(value["slack_channel"] or "").strip()[:80]
    return value


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return get()


# --- who ------------------------------------------------------------------------------------


def can_raise(user):
    return bool(
        get()["enabled"]
        and getattr(user, "is_authenticated", False)
        and user.is_active
        and getattr(user, "is_approved", False)
    )


def is_responder(user):
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    if user.is_staff or user.is_superuser:
        return True
    return user.groups.filter(name__in=RESPONDER_GROUPS).exists()


def can_see(user):
    """May this person see other people's open distress calls on the map?"""
    cfg = get()
    if not cfg["enabled"] or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    if not getattr(user, "is_approved", False):
        return False
    return cfg["visibility"] == "approved" or is_responder(user)


def open_call(user):
    if not getattr(user, "is_authenticated", False):
        return None
    return DistressCall.objects.filter(user=user, cancelled_at__isnull=True).first()


# --- where ----------------------------------------------------------------------------------


def position(user, now=None):
    """(point, source, at): the live position (device or APRS), else Home, else the ZIP
    centre; (None, "", None) when there's nothing."""
    from . import places, presence

    now = now or timezone.now()
    p = presence.get(user)
    if (
        p.pk
        and p.location is not None
        and p.located_at is not None
        and p.status not in ("home", "work")
    ):
        if (now - p.located_at).total_seconds() <= max(p.age_out_minutes, 60) * 60:
            return p.location, p.source or "live", p.located_at
    saved = places.for_user(user)
    for kind in ("work", "home") if p.status == "work" else ("home",):
        if kind in saved:
            return saved[kind].location, kind, None
    if user.zip_location is not None:
        return user.zip_location, "zip", None
    return None, "", None


SOURCE_LABELS = {
    "live": "live position", "aprs": "live position (via APRS)", "home": "their Home place",
    "work": "their Work place", "zip": "their ZIP code centre", "": "no location",
}  # fmt: skip


# --- raising, updates, closing ----------------------------------------------------------------


def raise_call(user, kind, reason="", now=None):
    if not can_raise(user):
        raise DistressProblem("Distress calls aren't available to this account.")
    if kind not in dict(DistressCall.Kind.choices):
        raise DistressProblem("Choose PAN-PAN or MAYDAY.")
    now = now or timezone.now()
    point, source, at = position(user, now)
    with transaction.atomic():
        existing = (
            DistressCall.objects.select_for_update()
            .filter(user=user, cancelled_at__isnull=True)
            .first()
        )
        if existing is not None:
            # Raising again: a MAYDAY upgrades a PAN-PAN; the reason is added as an update.
            if kind == "mayday" and existing.kind == "pan":
                existing.kind = "mayday"
                existing.save(update_fields=["kind"])
                _later(existing, "upgrade", reason)
            elif reason:
                add_update(existing, user, reason)
            return existing
        call = DistressCall.objects.create(
            user=user, kind=kind, reason=" ".join((reason or "").split())[:500],
            raised_at=now, location=point, location_source=source, located_at=at,
        )  # fmt: skip
    _later(call, "raised")
    return call


def add_update(call, by, text, now=None):
    text = " ".join((text or "").split())[:500]
    if not text or not call.is_open:
        raise DistressProblem("Write the update first.")
    now = now or timezone.now()
    call.updates = [*call.updates, {"at": now.isoformat(), "text": text}][-50:]
    call.save(update_fields=["updates"])
    _later(call, "update", text)


def cancel(call, by, reason, now=None):
    reason = " ".join((reason or "").split())[:500]
    if not reason:
        raise DistressProblem("Say why it's over (for example: help arrived).")
    if not call.is_open:
        raise DistressProblem("That distress call is already closed.")
    call.cancelled_at = now or timezone.now()
    call.cancel_reason = reason
    call.cancelled_by = by
    call.save(update_fields=["cancelled_at", "cancel_reason", "cancelled_by"])
    _later(call, "cancelled")


def moved(user, now=None):
    """After a new live position (device or APRS): follow it, and post it to the Slack
    thread when it has moved far enough, no more often than Config allows."""
    call = open_call(user)
    if call is None:
        return
    now = now or timezone.now()
    point, source, at = position(user, now)
    if point is None or source not in ("live", "aprs"):
        return
    old = call.location
    call.location, call.location_source, call.located_at = point, source, at
    call.save(update_fields=["location", "location_source", "located_at"])
    cfg = get()
    far = old is None or _metres(old, point) >= cfg["update_metres"]
    due = call.slack_posted_at is None or (now - call.slack_posted_at).total_seconds() >= (
        cfg["update_minutes"] * 60
    )
    if far and due:
        DistressCall.objects.filter(pk=call.pk).update(slack_posted_at=now)
        _later(call, "moved")


def _metres(a, b):
    from math import asin, cos, radians, sin, sqrt

    lat1, lon1, lat2, lon2 = map(radians, (a.y, a.x, b.y, b.x))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * asin(sqrt(h))


def _later(call, event, text=""):
    from .tasks import distress_slack

    pk = call.pk
    transaction.on_commit(lambda: distress_slack.delay(pk, event, text))


# --- the map --------------------------------------------------------------------------------


def _iso(when):
    return when.isoformat().replace("+00:00", "Z") if when else None


def features(viewer, now=None):
    """Open distress calls this viewer may see, as GeoJSON features at their current
    position."""
    now = now or timezone.now()
    calls = DistressCall.objects.filter(cancelled_at__isnull=True).select_related("user")
    if not can_see(viewer):
        calls = calls.filter(user=viewer) if getattr(viewer, "is_authenticated", False) else []
    out = []
    for call in calls:
        point, source, at = position(call.user, now)
        if point is None or source not in ("live", "aprs"):
            point, source, at = call.location, call.location_source, call.located_at
        if point is None:
            continue
        u = call.user
        out.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(point.x, 5), round(point.y, 5)]},
            "properties": {
                "id": call.pk, "kind": call.kind, "label": call.get_kind_display(),
                "name": u.display_name, "callsign": u.callsign or "",
                "reason": call.reason, "raised": _iso(call.raised_at),
                "located": _iso(at), "source": SOURCE_LABELS.get(source, ""),
                "updates": call.updates[-3:], "mine": u.pk == getattr(viewer, "pk", None),
            },
        })  # fmt: skip
    return {"type": "FeatureCollection", "features": out}


# --- Slack (FR-165) -------------------------------------------------------------------------


def _where(call):
    point = call.location
    if point is None:
        return "Location unknown"
    return (
        f"<https://www.google.com/maps?q={point.y:.5f},{point.x:.5f}|{point.y:.5f}, {point.x:.5f}>"
        f" ({SOURCE_LABELS.get(call.location_source, '')})"
    )


def _who(call):
    from apps.aprs.messages import _esc

    u = call.user
    name = u.display_name
    return _esc(name) + (f" ({_esc(u.callsign)})" if u.callsign and u.callsign not in name else "")


def local_label(when):
    """ "Dec 16 18:24 CST": the site's local time (Config → Reports), never UTC alone."""
    from apps.slack.blocks import site_zone

    zone = site_zone()
    when = when.astimezone(zone) if zone else when
    return when.strftime("%b %-d %H:%M %Z")


def slack_text(call, event, text=""):
    from apps.aprs.messages import _esc

    icon = "🆘" if call.kind == "mayday" else "⚠️"
    when = local_label(timezone.now())
    if event == "raised":
        return (
            f"{icon} *{call.get_kind_display()}* from {_who(call)}"
            + (f": {_esc(call.reason)}" if call.reason else "")
            + f"\n📍 {_where(call)}\nRaised {local_label(call.raised_at)}. "
            "_Not a life-safety system: if life is at risk, call 911._"
        )
    if event == "upgrade":
        note = f": {_esc(text)}" if text else ""
        return f"🆘 *Upgraded to MAYDAY* by {_who(call)}{note} ({when})"
    if event == "update":
        return f"💬 Update from {_who(call)} ({when}): {_esc(text)}"
    if event == "moved":
        return f"📍 {_who(call)} has moved: {_where(call)} ({when})"
    if event == "cancelled":
        by = ""
        if call.cancelled_by_id and call.cancelled_by_id != call.user_id:
            by = f" by an administrator ({_esc(call.cancelled_by.display_name)})"
        return (
            f"✅ *{call.get_kind_display()} closed*{by} ({local_label(call.cancelled_at)}): "
            f"{_esc(call.cancel_reason)}"
        )
    return text


def post(call_id, event, text=""):
    """Send one Slack message about a call: the first to the channel (bot) and the rest in
    its thread; with a webhook only, each as its own message. Returns True if sent."""
    from apps.aprs.messages import _bot
    from apps.core.crypto import SecretUnavailable, decrypt
    from apps.slack import relay
    from apps.slack.delivery import DeliveryError

    call = DistressCall.objects.select_related("user", "cancelled_by").filter(pk=call_id).first()
    if call is None:
        return False
    cfg = get()
    message = slack_text(call, event, text)
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": message}}]
    bot = _bot() if cfg["slack_channel"] else None
    try:
        if bot is not None:
            if call.slack_ts:
                bot.post(call.slack_channel, message, blocks, thread_ts=call.slack_ts,
                         reply_broadcast=event in ("upgrade", "cancelled"))  # fmt: skip
            else:
                posted = bot.post(cfg["slack_channel"], message, blocks)
                DistressCall.objects.filter(pk=call.pk).update(
                    slack_channel=posted.channel_id, slack_ts=posted.ts
                )
            return True
        if cfg["webhook_encrypted"]:
            try:
                url = decrypt(cfg["webhook_encrypted"])
            except SecretUnavailable:
                return False
            if call.slack_ts or event != "raised":
                message = f"[{call.get_kind_display()} from {call.user.display_name}] " + message
            relay.make_webhook(url).post(message, blocks)
            return True
    except DeliveryError:
        logger.warning("Distress call %s: Slack post failed", call.pk, exc_info=True)
    return False
