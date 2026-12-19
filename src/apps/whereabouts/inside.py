"""Who and what is inside an NWS alert right now (owner request 2026-12-19), for the alert's
pop-up in the app, its Slack post, My Alerts and the Tornado Warning direct message.

Inside means within the alert's polygon (zone-based alerts: their zones' union); nothing
outside it is listed. What counts:

- **People**: the People positions layer's Everyone show (the newest of Spotter Network,
  APRS and the app; else Home for those who allow it), only when that layer is on, and
  in the app only for those allowed to see it.
- **Home and Work**: members' saved places, for those who allow their Home on the People
  positions layer (the same choice covers Work, owner decision 2026-12-19); and, in the
  app, the viewer's own, always.
- **Place lists**: public lists an administrator includes in alerts (Config → Place
  lists), and, in the app, the viewer's own lists they include.
- **FCC licensees** placed only at their licence address (or its ZIP code centre) are
  counted, not listed (there can be tens of thousands in a watch); the app lists them for
  warnings, up to FCC_LISTED (owner decision 2026-12-19).
"""

import logging
from datetime import datetime

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from . import config, resolve

logger = logging.getLogger(__name__)
CACHE_SECONDS = 60
FCC_LISTED = 500
PLACE_SOURCES = {
    "home_place": "Home (their saved place)",
    "work_place": "Work (their saved place)",
    "list": "Place list",
}


def is_warning(alert):
    et = alert.event_type
    return et.significance == "W" or et.name.endswith(" Warning")


def is_tornado_warning(alert):
    et = alert.event_type
    return (et.phenomenon, et.significance) == ("TO", "W") or et.name == "Tornado Warning"


def _row(kind, name, source, *, calls=(), at=None, user_id=None, where="", lat=None, lon=None):
    return {
        "kind": kind,  # person, place (Home/Work or a list's), fcc
        "name": name or "",
        "calls": [c for c in calls if c],
        "source": source,  # a key of resolve.SOURCES or PLACE_SOURCES
        "source_label": resolve.SOURCES.get(source) or PLACE_SOURCES.get(source, source),
        "at": at,
        "user_id": user_id,
        "where": where,  # a place's list name, or Home/Work
        "lat": lat,
        "lon": lon,
    }


def _people(geom):
    """([person rows], [FCC rows]) inside, from the People positions resolver."""
    prepared = geom.prepared
    west, south, east, north = geom.extent
    from django.contrib.gis.geos import Point

    def inside(lat, lon):
        return (west <= lon <= east and south <= lat <= north
                and prepared.contains(Point(lon, lat, srid=4326)))  # fmt: skip

    placed, covered = resolve.placed("everyone")
    people = [
        _row("person", p.name, source, calls=p.calls, at=at, user_id=p.user_id, lat=lat, lon=lon)
        for p, source, at, lat, lon in placed
        if inside(lat, lon)
    ]
    rows, _more = resolve.fcc_fallback(
        "everyone", (west, south, east, north), covered, None, resolve.member_calls()
    )
    fcc = [
        _row("fcc", p.name, source, calls=p.calls, user_id=p.user_id, lat=lat, lon=lon)
        for p, source, _at, lat, lon in rows
        if inside(lat, lon)
    ]
    return people, fcc


def _saved_places(geom, user_ids=None):
    """Home and Work rows inside: of those who allow it, or of these people."""
    from apps.accounts.models import SavedPlace, User

    query = SavedPlace.objects.filter(location__within=geom).select_related("user")
    if user_ids is None:
        query = query.filter(user__is_active=True, user__approval_status=User.Approval.APPROVED,
                             user__home_in_positions=True)  # fmt: skip
    else:
        query = query.filter(user_id__in=user_ids)
    return [
        _row(
            "place",
            p.user.get_full_name() or p.user.username,
            f"{p.kind}_place",
            calls=[(p.user.callsign or "").upper(), (p.user.gmrs_callsign or "").upper()],
            user_id=p.user_id,
            where=p.get_kind_display(),
            lat=p.location.y,
            lon=p.location.x,
        )  # fmt: skip
        for p in query.order_by("user_id", "kind")
    ]


def _list_places(geom, owner=None):
    """Place list items inside (a point within, or an area overlapping): the public lists
    included in alerts, or this person's own included lists."""
    from apps.placefiles.models import PlaceItem, PlaceList

    query = PlaceItem.objects.filter(list__in_alerts=True, geom__intersects=geom)
    if owner is None:
        query = query.filter(list__status=PlaceList.Status.PUBLIC, list__is_enabled=True)
    else:
        query = query.filter(list__owner=owner).exclude(list__status=PlaceList.Status.PUBLIC)
    out = []
    for item in query.select_related("list").order_by("list__sort", "list__name", "sort", "name"):
        point = item.geom.point_on_surface if item.geom.geom_type != "Point" else item.geom
        out.append(_row("place", item.name, "list", where=item.list.name,
                        lat=point.y, lon=point.x))  # fmt: skip
    return out


def shared(alert):
    """What's inside for everyone allowed to see it (cached a minute per alert version):
    {"people", "homes", "places", "fcc", "fcc_count", "people_on", "as_of"}."""
    stamp = alert.last_sent_at.timestamp() if alert.last_sent_at else 0
    key = f"whereabouts:inside:{alert.pk}:{stamp}"
    found = cache.get(key)
    if found is not None:
        return found
    geom = alert.geom
    out = {"people": [], "homes": [], "places": [], "fcc": [], "fcc_count": 0,
           "people_on": config.get()["enabled"], "as_of": timezone.now()}  # fmt: skip
    if geom is not None and not geom.empty:
        if out["people_on"]:
            people, fcc = _people(geom)
            out["homes"] = _saved_places(geom)
            # Someone shown at their Home already: their Home place isn't listed again.
            at_home = {r["user_id"] for r in people if r["source"] == "home"}
            out["homes"] = [
                r for r in out["homes"]
                if not (r["source"] == "home_place" and r["user_id"] in at_home)
            ]  # fmt: skip
            out["people"] = sorted(people, key=lambda r: (r["name"].lower(), r["calls"]))
            out["fcc_count"] = len(fcc)
            out["fcc"] = sorted(fcc, key=lambda r: (r["name"].lower(), r["calls"]))[:FCC_LISTED]
        out["places"] = _list_places(geom)
    cache.set(key, out, CACHE_SECONDS)
    return out


def for_viewer(alert, user):
    """What this person may see inside the alert, for its pop-up: {"rows", "people_shown",
    "fcc_count", "fcc_listed", "as_of"}; rows in order: people, Home and Work, places."""
    from apps.accounts.suspension import is_admin

    data = shared(alert)
    signed_in = bool(getattr(user, "is_authenticated", False))
    people_ok = signed_in and config.visible_to(user)
    rows = []
    if people_ok:
        rows += data["people"] + data["homes"]
    if signed_in and alert.geom is not None and not alert.geom.empty:
        listed = {(r["user_id"], r["source"]) for r in rows}
        rows += [r for r in _saved_places(alert.geom, [user.pk])
                 if (r["user_id"], r["source"]) not in listed]  # fmt: skip
    rows += data["places"]
    if signed_in and alert.geom is not None and not alert.geom.empty:
        rows += _list_places(alert.geom, owner=user)
    fcc = data["fcc"] if people_ok and is_warning(alert) else []
    viewer_links = signed_in and getattr(user, "is_approved", False)
    for r in rows + fcc:
        r["url"] = reverse("person", args=[r["user_id"]]) if r["user_id"] and viewer_links else ""
    return {
        "rows": rows,
        "fcc": fcc,
        "people_shown": people_ok,
        "fcc_count": data["fcc_count"] if people_ok else 0,
        "fcc_more": max(0, data["fcc_count"] - len(fcc)) if fcc else 0,
        "as_of": data["as_of"],
        "admin": signed_in and is_admin(user),
    }


# --- Slack ------------------------------------------------------------------------------------


def _local(when):
    """ "14:35 CST" in the site's zone (owner preference: local time, not Z)."""
    from apps.slack.blocks import site_zone

    if isinstance(when, str):
        when = datetime.fromisoformat(when)
    zone = site_zone()
    return f"{when.astimezone(zone):%H:%M %Z}" if zone else f"{when:%H:%M %Z}"


def slack_line(row, base_url):
    from apps.slack.blocks import _esc

    name = _esc(row["name"] or "—")
    if row["user_id"] and base_url:
        name = f"<{base_url}{reverse('person', args=[row['user_id']])}|{name}>"
    calls = f" ({', '.join(row['calls'])})" if row["calls"] else ""
    if row["source"] == "list":
        return f"• 📍 {name} · {_esc(row['where'])}"
    if row["kind"] == "place":
        icon = "🏠" if row["source"] == "home_place" else "💼"
        return f"• {icon} {name}{calls} · {row['where']} (saved place)"
    when = f" at {_local(row['at'])}" if row["at"] else ""
    return f"• {name}{calls} · {_esc(row['source_label'])}{when}"


def slack_text(alert, cfg=None):
    """The alert post's "Inside now" lines (mrkdwn), or "" when Config says not to or
    there's nothing to list."""
    from django.conf import settings

    cfg = cfg or config.get()
    if not cfg["alert_slack"] or alert.geom is None:
        return ""
    data = shared(alert)
    rows = data["people"] + data["homes"] + data["places"]
    if not rows and not data["fcc_count"]:
        return ""
    limit = cfg["alert_slack_max"]
    base_url = getattr(settings, "PUBLIC_BASE_URL", "").rstrip("/")
    lines = [f"*Inside now* (as of {_local(data['as_of'])}):"]
    lines += [slack_line(r, base_url) for r in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"…and {len(rows) - limit} more (open the alert on the map to see them all)")
    if data["fcc_count"]:
        n = data["fcc_count"]
        where = "their licence addresses" if n != 1 else "their licence address"
        lines.append(f"Also {n:,} FCC licensee{'s' if n != 1 else ''} at {where}.")
    text = "\n".join(lines)
    return text if len(text) <= 2900 else text[:2899].rsplit("\n", 1)[0] + "\n…"


# --- the viewer's own position -----------------------------------------------------------------


def my_position(user, now=None):
    """Where the app thinks this person is now: {"lat", "lon", "source", "label", "at"} or
    None. Their live dot (the app, APRS, or Home/Work status at the saved place), else a
    current Spotter Network or APRS position from People positions."""
    from apps.accounts import presence as presence_mod
    from apps.accounts.models import UserPresence

    now = now or timezone.now()
    p = UserPresence.objects.filter(user=user).select_related("user").first()
    dot = presence_mod.live(p, now) if p is not None else None
    if dot is not None:
        if p.status in presence_mod.STATIC:
            source = "place"
        else:
            source = "aprs" if dot.get("source") == "aprs" else "app"
        return {"lat": dot["location"].y, "lon": dot["location"].x, "source": source,
                "label": resolve.SOURCES[source] if source != "place" else
                f"Your {p.get_status_display()} (your status)", "at": dot["at"]}  # fmt: skip
    person = resolve.gather(now).get(f"u{user.pk}")
    if person is not None:
        current = [x for x in person.positions if x[1] in ("sn", "aprs") and x[0] is not None]
        if current:
            at, source, lat, lon = max(current, key=lambda x: x[0])
            return {"lat": lat, "lon": lon, "source": source,
                    "label": resolve.SOURCES[source], "at": at}  # fmt: skip
    return None


def alerts_at(lat, lon, now=None):
    """Active alerts whose polygon holds this point, most important first."""
    from django.contrib.gis.geos import Point

    from apps.core import mapdata

    return list(
        mapdata.active_alerts(now)
        .filter(geom__contains=Point(lon, lat, srid=4326))
        .select_related("latest_version")
    )


# --- Tornado Warning direct messages -----------------------------------------------------------

DM_KEY = "whereabouts:tornado-dm:{}:{}"
DM_KEEP = 12 * 3600  # seconds: once per person per warning


def tornado_text(alert, where, base_url):
    from apps.slack.blocks import _esc

    version = alert.latest_version
    end = alert.ends_at or alert.expires_at
    lines = [f"🌪️ *You're inside a {_esc(alert.event_type.name)}*"]
    if alert.area_desc:
        lines.append(_esc(alert.area_desc))
    if version and version.headline:
        lines.append(_esc(version.headline))
    lines.append(
        (f"Until {_local(end)}. " if end else "")
        + f"Your position: {_esc(where['label'])}"
        + (f", {_local(where['at'])}" if where.get("at") else "")
        + ". If you're there, take shelter now."
    )
    if base_url:
        lines.append(f"<{base_url}/|Open the map> · Turn these messages off in "
                     f"<{base_url}{reverse('places-tracking')}|Location tracking>")  # fmt: skip
    return "\n".join(lines)


def tornado_dms(now=None):
    """Send a Slack direct message to each member inside an active Tornado Warning (owner
    request 2026-12-19): those who haven't turned it off, are linked to Slack and whose
    position the app knows. Once per person per warning. Returns how many were sent."""
    from django.conf import settings

    from apps.accounts.models import User
    from apps.aprs.messages import _bot
    from apps.core import mapdata
    from apps.slack.delivery import DeliveryError

    now = now or timezone.now()
    warnings = [a for a in mapdata.active_alerts(now).filter(geom__isnull=False)
                .select_related("latest_version") if is_tornado_warning(a)]  # fmt: skip
    if not warnings:
        return 0
    people = User.objects.filter(
        is_active=True, approval_status=User.Approval.APPROVED, tornado_dm=True,
        slack_user_id__isnull=False,
    ).exclude(slack_user_id="")  # fmt: skip
    bot = None
    base_url = getattr(settings, "PUBLIC_BASE_URL", "").rstrip("/")
    sent = 0
    from django.contrib.gis.geos import Point

    for user in people:
        where = my_position(user, now)
        if where is None:
            continue
        point = Point(where["lon"], where["lat"], srid=4326)
        for alert in warnings:
            if not alert.geom.contains(point):
                continue
            if not cache.add(DM_KEY.format(alert.pk, user.pk), 1, DM_KEEP):
                continue  # told already
            bot = bot or _bot()
            if bot is None:
                cache.delete(DM_KEY.format(alert.pk, user.pk))
                return sent  # no Slack bot: nothing can be sent
            text = tornado_text(alert, where, base_url)
            blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
            try:
                bot.post(user.slack_user_id, text, blocks)
                sent += 1
            except DeliveryError:
                cache.delete(DM_KEY.format(alert.pk, user.pk))  # tried again next time
                logger.warning("Tornado DM to user %s failed", user.pk, exc_info=True)
    return sent
