"""The signed-in person's own alerts (owner requests 2026-12-19): where the app thinks they
are, My Alerts (alerts and outlooks there), Slack direct messages for the alert types they
choose, and pop-up notices in the app.

**Where they are**: the newest of their live dot (the app or APRS), their Home or Work
status (as of when the app last saw them), and APRS or Spotter Network positions from
People positions. Older than their own limit (1 hour unless they change it, Places →
Location tracking), it gives way to their FCC license address; with none, their Home or
Work, whichever was set last; with neither, the old position, marked as old. Only they see
it (on their map, and in My Alerts).
"""

import logging
from datetime import timedelta

from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from . import resolve

logger = logging.getLogger(__name__)

STALE_CHOICES = {15: "15 minutes", 30: "30 minutes", 60: "1 hour", 120: "2 hours",
                 240: "4 hours", 720: "12 hours", 1440: "24 hours"}  # fmt: skip
DM_KEY = "whereabouts:alert-dm:{}:{}"
DM_KEEP = 12 * 3600  # seconds: once per person per alert
DM_RESULT_KEY = "whereabouts:alert-dm-result:{}:{}"  # what happened, for Config's check
NOTICE_LOOKBACK = timedelta(minutes=10)  # APRS messages on a page's first check


def _label(source, status=""):
    if source == "place":
        return f"Your {status} (your status)"
    if source == "uls":
        return "Your FCC license address"
    if source in ("home_place", "work_place"):
        return f"Your {'Home' if source == 'home_place' else 'Work'} (saved place)"
    return resolve.SOURCES.get(source, source)


def _current(user, now, stale_minutes):
    """[(at, source, lat, lon, label)] with times: the app, APRS, Spotter Network."""
    from apps.accounts.models import UserPresence
    from apps.accounts.presence import STATIC, static_place

    out = []
    p = UserPresence.objects.filter(user=user).first()
    if p is not None and p.status in STATIC:
        point = static_place(user, p.status)
        at = max([t for t in (p.located_at, user.last_seen_at) if t], default=None)
        if point is not None and at is not None:
            out.append((at, "place", point.y, point.x, _label("place", p.get_status_display())))
    elif p is not None and p.location is not None and p.located_at is not None:
        source = "aprs" if p.source == "aprs" else "app"
        out.append((p.located_at, source, p.location.y, p.location.x, _label(source)))
    person = resolve.gather(now, stale_minutes).get(f"u{user.pk}")
    for at, source, lat, lon in person.positions if person else []:
        if source in ("sn", "aprs") and at is not None:
            out.append((at, source, lat, lon, _label(source)))
    return out


def _license(user):
    from apps.uls.models import License, Precision

    calls = [c.upper() for c in (user.callsign, user.gmrs_callsign) if c]
    for call in calls:
        lic = (License.objects.filter(callsign=call, location__isnull=False)
               .exclude(precision=Precision.HIDDEN).only("location").first())  # fmt: skip
        if lic is not None:
            return lic.location
    return None


def my_position(user, now=None):
    """{"lat", "lon", "source", "label", "at", "old"} or None (see the module notes)."""
    from apps.accounts.models import SavedPlace

    now = now or timezone.now()
    stale = user.my_alerts_stale_minutes or 60
    current = _current(user, now, stale)
    newest = max(current, key=lambda x: x[0]) if current else None

    def result(at, source, lat, lon, label, old=False):
        return {"lat": lat, "lon": lon, "source": source, "label": label, "at": at, "old": old}

    if newest is not None and now - newest[0] <= timedelta(minutes=stale):
        return result(*newest)
    license = _license(user)
    if license is not None:
        return result(None, "uls", license.y, license.x, _label("uls"))
    place = SavedPlace.objects.filter(user=user).order_by("-updated_at").first()
    if place is not None:
        source = f"{place.kind}_place"
        return result(None, source, place.location.y, place.location.x, _label(source))
    if newest is not None:
        return result(*newest, old=True)
    return None


def alerts_at(lat, lon, now=None, viewer=None):
    """Active alerts whose polygon holds this point, most important first (and the test
    warnings the viewer may see)."""
    from apps.core import mapdata

    return list(
        mapdata.active_alerts(now, viewer)
        .filter(geom__contains=Point(lon, lat, srid=4326))
        .select_related("latest_version")
    )


# --- outlooks ----------------------------------------------------------------------------------

KIND_ORDER = ["MD", "D1", "D2", "D3", "D48", "FW1", "FW2"]
HAZARDS = {"torn": "Tornado", "hail": "Hail", "wind": "Wind"}


def _labels_at(layer, point):
    from apps.alerts import spc

    return [props for props, geom in spc.layer_features(layer) if geom.contains(point)]


def spc_at(lat, lon, now=None):
    """SPC outlooks and Mesoscale Discussions in effect or ahead at this point:
    [{"kind", "title", "detail", "url", "id"}], most pressing first."""
    from apps.alerts import spc
    from apps.alerts.models import SpcProduct

    point = Point(lon, lat, srid=4326)
    out = []
    products = sorted(spc.current_products(now), key=lambda p: (KIND_ORDER.index(p.kind)
                      if p.kind in KIND_ORDER else 99, p.valid_from or p.issued_at))  # fmt: skip
    for p in products:
        name = SpcProduct.Kind(p.kind).label
        layers = p.raw or {}
        if p.kind == "MD":
            if p.geom is not None and p.geom.contains(point):
                title = f"Mesoscale Discussion #{p.md_number}"
                out.append({"kind": p.kind, "id": f"spc-{p.pk}", "url": p.source_url,
                            "title": title, "detail": ""})  # fmt: skip
            continue
        if p.kind in ("D1", "D2", "D3"):
            cats = [x.get("LABEL") for x in _labels_at(layers.get("cat"), point)]
            top = max(cats, key=spc.category_rank, default="")
            if not top:
                continue
            bits = []
            for key, hazard in HAZARDS.items():
                best, extra = None, ""
                for props in _labels_at(layers.get(key), point):
                    what, value = spc.hazard_label(props.get("LABEL"))
                    if what == "prob" and (best is None or value > best):
                        best = value
                    elif what in ("sign", "cig"):
                        extra = " (significant)"
                if best:
                    bits.append(f"{hazard} {round(best * 100)}%{extra}")
            out.append({"kind": p.kind, "id": f"spc-{p.pk}", "url": p.source_url,
                        "title": f"{name}: {spc.CATEGORY_NAMES.get(top, top)}",
                        "detail": " · ".join(bits)})  # fmt: skip
            continue
        labels = []
        for layer in layers.values():
            for props in _labels_at(layer, point):
                label = props.get("LABEL2") or props.get("LABEL") or ""
                if label and label not in labels:
                    labels.append(label)
        if labels:
            out.append({"kind": p.kind, "id": f"spc-{p.pk}", "url": p.source_url,
                        "title": name, "detail": " · ".join(labels)})  # fmt: skip
    return out


def office_outlooks_at(lat, lon):
    """The Outlooks panel's rows (HWO and flood discussions) for offices covering here."""
    from apps.alerts import outlooks

    point = Point(lon, lat, srid=4326)
    return [
        r for r in outlooks.current()
        if r["office"].boundary is not None and r["office"].boundary.contains(point)
    ]  # fmt: skip


# --- Slack direct messages ---------------------------------------------------------------------


def dm_choices():
    """Event type names a person can choose for direct messages, most important first."""
    from django.db.models import F

    from apps.alerts.models import EventType

    return list(
        EventType.objects.filter(is_active=True)
        .order_by(F("priority").asc(nulls_last=True), "name")
        .values_list("name", flat=True)
    )


def dm_text(alert, where, base_url):
    from apps.slack.blocks import _esc

    from .inside import _local

    version = alert.latest_version
    end = alert.ends_at or alert.expires_at
    et = alert.event_type
    lines = [f"{et.emoji or '⚠️'} *You're inside a {_esc(et.name)}*"]
    if alert.is_test:
        lines = ["🧪 *TEST MESSAGE ONLY — this is not a real warning.*",
                 f"{et.emoji or '⚠️'} *You're inside a TEST {_esc(et.name)}*"]  # fmt: skip
    if alert.area_desc:
        lines.append(_esc(alert.area_desc))
    if version and version.headline:
        lines.append(_esc(version.headline))
    when = f"Until {_local(end)}. " if end else ""
    seen = f", {_local(where['at'])}" if where.get("at") else ""
    lines.append(f"{when}Where we think you are: {_esc(where['label'])}{seen}.")
    if (et.phenomenon, et.significance) == ("TO", "W") and not alert.is_test:
        lines.append("If you're there, take shelter now.")
    if base_url:
        lines.append(f"<{base_url}/|Open the map> · Choose these messages in "
                     f"<{base_url}{reverse('places-tracking')}|Location tracking>")  # fmt: skip
    return "\n".join(lines)


def _bot():
    """The Slack bot, or None (webhook delivery can't send direct messages)."""
    from apps.aprs import messages

    return messages._bot()


def _fill_slack_links():
    """Slack IDs for people who linked Sign in with Slack before it was recorded."""
    from allauth.socialaccount.models import SocialAccount
    from django.db.models import Q

    from apps.accounts.adapters import slack_link
    from apps.accounts.models import User

    missing = User.objects.filter(
        Q(slack_user_id__isnull=True) | Q(slack_user_id=""), is_active=True,
        pk__in=SocialAccount.objects.filter(provider="slack").values("user_id"),
    )  # fmt: skip
    for user in missing:
        slack_link(user)


def alert_dms(now=None):
    """Send each member a Slack direct message when where we think they are is inside an
    active alert of a type they chose (owner requests 2026-12-19; Tornado Warning unless
    they change it). Once per person per alert. Returns how many were sent."""
    from django.conf import settings

    from apps.accounts.models import User
    from apps.core import mapdata
    from apps.slack.delivery import DeliveryError

    now = now or timezone.now()
    from apps.alerts import testwarn

    alerts = list(mapdata.active_alerts(now, tests=True).filter(geom__isnull=False)
                  .select_related("latest_version"))  # fmt: skip
    if not alerts:
        return 0
    _fill_slack_links()
    people = User.objects.filter(
        is_active=True, approval_status=User.Approval.APPROVED, slack_user_id__isnull=False,
        dm_events__overlap=list({a.event_type.name for a in alerts}),
    ).exclude(slack_user_id="")  # fmt: skip
    bot, sent = None, 0
    base_url = getattr(settings, "PUBLIC_BASE_URL", "").rstrip("/")
    for user in people:
        where = my_position(user, now)
        if where is None:
            continue
        point = Point(where["lon"], where["lat"], srid=4326)
        for alert in alerts:
            if alert.event_type.name not in user.dm_events or not alert.geom.contains(point):
                continue
            if not testwarn.can_see(alert, user):
                continue
            key = DM_KEY.format(alert.pk, user.pk)
            if not cache.add(key, 1, DM_KEEP):
                continue  # told already
            bot = bot or _bot()
            if bot is None:
                cache.delete(key)
                return sent  # no Slack bot: nothing can be sent
            result = DM_RESULT_KEY.format(alert.pk, user.pk)
            try:
                text = dm_text(alert, where, base_url)
                block = {"type": "section", "text": {"type": "mrkdwn", "text": text}}
                bot.post(user.slack_user_id, text, [block])
                sent += 1
                cache.set(result, {"ok": True, "at": now.isoformat()}, DM_KEEP)
            except Exception as exc:  # noqa: BLE001  one person's failure doesn't stop the rest
                cache.delete(key)  # tried again next time
                cache.set(result, {"ok": False, "at": now.isoformat(), "error": str(exc)[:200]},
                          DM_KEEP)  # fmt: skip
                if not isinstance(exc, DeliveryError):
                    logger.exception("Alert DM to user %s failed", user.pk)
                else:
                    logger.warning("Alert DM to user %s failed: %s", user.pk, exc)
    return sent


SLACK_WHY_NOT = {
    "none": "your account isn't linked to Slack",
    "other": "your Slack sign-in is in another workspace",
    "nobot": "the Slack bot isn't set up",
    "taken": "your Slack user is on another account",
}


def check(user, alert, now=None):
    """For Config → Test warnings: is this person inside the alert, will they get a Slack
    direct message and a pop-up, and if not, why. {"inside", "where", "dm", "popup"}, where
    dm and popup are (ok, note)."""
    from apps.accounts.adapters import slack_link
    from apps.alerts import testwarn

    now = now or timezone.now()
    where = my_position(user, now)
    spot = Point(where["lon"], where["lat"], srid=4326) if where else None
    inside = bool(spot and alert.geom and alert.geom.contains(spot))
    place = (f"{where['label']}" + (" (old)" if where.get("old") else "")) if where else ""
    if not where:
        dm = popup = (False, "we don't know where you are (Location tracking)")
    elif not inside:
        dm = popup = (False, f"where we think you are ({place}) is outside it")
    else:
        dm = popup = (True, "")
    if dm[0]:
        slack_id, why = slack_link(user)
        if alert.event_type.name not in user.dm_events:
            dm = (False, f"{alert.event_type.name} isn't ticked in your direct message types")
        elif not slack_id:
            dm = (False, SLACK_WHY_NOT.get(why, why))
        elif not testwarn.can_see(alert, user):
            dm = (False, "you can't see this warning")
        elif _bot() is None:
            dm = (False, "Slack delivery isn't the bot (Config → Slack Streams → Delivery)")
        else:
            got = cache.get(DM_RESULT_KEY.format(alert.pk, user.pk))
            if got and got["ok"]:
                dm = (True, "sent")
            elif got:
                dm = (False, f"Slack refused it: {got['error']} (tried again every 30 s)")
            else:
                dm = (True, "due within 30 seconds")
    if popup[0] and user.toast_my_alerts:
        popup = (True, "shows on the public site's pages while one is open")
    elif popup[0]:
        popup = (False, "pop-up notices for My Alerts are off (Location tracking)")
    return {"inside": inside, "where": place, "dm": dm, "popup": popup}


# --- pop-up notices in the app -----------------------------------------------------------------


def notices(user, since=None, now=None):
    """New things to pop up for this person: [{"id", "kind", "title", "text", "url"}].
    My Alerts (alerts and Mesoscale Discussions where we think they are; the page keeps
    which it has shown) when they chose it, and APRS messages they received since `since`
    when they chose that."""
    from apps.aprs import messages as aprs_messages
    from apps.aprs.models import AprsMessage
    from apps.slack.blocks import alert_title

    from .inside import _local

    now = now or timezone.now()
    items = []
    if user.toast_my_alerts:
        where = my_position(user, now)
        if where is not None:
            for a in alerts_at(where["lat"], where["lon"], now, viewer=user):
                end = a.ends_at or a.expires_at
                items.append({
                    "id": f"alert-{a.pk}", "kind": "alert",
                    "title": alert_title(a, a.latest_version) if a.latest_version_id
                    else a.event_type.name,
                    "text": (a.latest_version.headline if a.latest_version_id else "")
                    or (f"Until {_local(end)}" if end else ""),
                    "url": reverse("alert-detail", args=[a.pk]), "detail": True,
                })  # fmt: skip
            for o in spc_at(where["lat"], where["lon"], now):
                if o["kind"] == "MD":
                    items.append({"id": o["id"], "kind": "outlook", "title": o["title"],
                                  "text": "SPC, where we think you are", "url": o["url"],
                                  "detail": False})  # fmt: skip
    if user.toast_aprs:
        since = since if since and now - since < timedelta(days=1) else now - NOTICE_LOOKBACK
        rows = (AprsMessage.objects.filter(aprs_messages.visible(user), kind="message",
                                           first_heard__gt=since)
                .exclude(from_user=user).order_by("first_heard")[:20])  # fmt: skip
        for m in rows:
            items.append({"id": f"aprs-{m.pk}", "kind": "aprs",
                          "title": f"APRS message from {m.source} to {m.addressee}",
                          "text": m.text, "url": reverse("aprs-messages"),
                          "detail": False})  # fmt: skip
    return items
