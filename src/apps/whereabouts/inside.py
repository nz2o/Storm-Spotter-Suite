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
- **FCC licensees** placed only at their license address (or its ZIP code centre) are
  counted, not listed (there can be tens of thousands in a watch); the app lists them for
  warnings, up to FCC_LISTED (owner decision 2026-12-19).

The signed-in person's own position, My Alerts and direct messages: apps.whereabouts.mine.
"""

from datetime import datetime

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from . import config, resolve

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


def slack_mentions(alert):
    """{user_id: Slack user ID} of members inside who asked to be @-mentioned in Slack alert
    posts, when Config → Slack Streams → Alert cards allows it."""
    from apps.accounts.models import User
    from apps.slack import cards

    if not cards.get()["mention_inside"] or alert.geom is None:
        return {}
    data = shared(alert)
    ids = {r["user_id"] for r in data["people"] + data["homes"] if r["user_id"]}
    if not ids:
        return {}
    return dict(
        User.objects.filter(pk__in=ids, slack_mention_inside=True, is_active=True)
        .exclude(slack_user_id__isnull=True).exclude(slack_user_id="")
        .values_list("pk", "slack_user_id")
    )  # fmt: skip


def slack_line(row, base_url, mentions=None):
    from apps.slack.blocks import _esc

    name = _esc(row["name"] or "—")
    if mentions and row["user_id"] in mentions:
        name = f"<@{mentions[row['user_id']]}>"  # they asked to be mentioned
    elif row["user_id"] and base_url:
        name = f"<{base_url}{reverse('person', args=[row['user_id']])}|{name}>"
    calls = f" ({', '.join(row['calls'])})" if row["calls"] else ""
    if row["source"] == "list":
        return f"• 📍 {name} · {_esc(row['where'])}"
    if row["kind"] == "place":
        icon = "🏠" if row["source"] == "home_place" else "💼"
        return f"• {icon} {name}{calls} · {row['where']} (saved place)"
    when = f" at {_local(row['at'])}" if row["at"] else ""
    return f"• {name}{calls} · {_esc(row['source_label'])}{when}"


def slack_points(alert, cfg=None, force=False):
    """Where the people, Home/Work and places listed in the Slack post are, for dots on its
    map: [{"lat", "lon", "kind"}] (kind person or place); [] when the list is off."""
    cfg = cfg or config.get()
    if not (cfg["alert_slack"] or force) or alert.geom is None:
        return []
    data = shared(alert)
    return [
        {"lat": r["lat"], "lon": r["lon"], "kind": "person" if r["kind"] == "person" else "place"}
        for r in _slack_rows(data)[: cfg["alert_slack_max"]]
        if r["lat"] is not None and r["lon"] is not None
    ]


# What the Slack post lists (owner decision 2026-12-19): people placed by APRS, Spotter
# Network or the app's live tracking (or their Home/Work status), and members' Home and
# Work; not place-list places or ZIP-code guesses, and FCC licensees only as a count. The
# app's pop-up still lists everything.
SLACK_PEOPLE_SOURCES = ("aprs", "sn", "app", "place", "home")


def _slack_rows(data):
    people = [r for r in data["people"] if r["source"] in SLACK_PEOPLE_SOURCES]
    return people + data["homes"]


def _slack_selection(alert, cfg, force):
    """What the Slack post lists: {"as_of", "rows", "more", "fcc", "fcc_rest"}, or None when
    Config says not to (force: list anyway, for a test posted on purpose) or there's
    nothing."""
    if not (cfg["alert_slack"] or force) or alert.geom is None:
        return None
    data = shared(alert)
    rows = _slack_rows(data)
    if not rows and not data["fcc_count"]:
        return None
    limit = cfg["alert_slack_max"]
    return {"as_of": data["as_of"], "rows": rows[:limit], "more": max(0, len(rows) - limit),
            "fcc": [], "fcc_rest": data["fcc_count"]}  # fmt: skip


def _fcc_rest_line(listed, rest):
    where = "their license addresses" if rest != 1 else "their license address"
    also, more = ("…and", " more") if listed else ("Also", "")
    return f"{also} {rest:,}{more} FCC licensee{'s' if rest != 1 else ''} at {where}."


def slack_text(alert, cfg=None, force=False, mentions=None):
    """The alert post's "Inside now" lines (mrkdwn), or "" when Config says not to or
    there's nothing to list. force: list them anyway (a test warning posted on purpose)."""
    from django.conf import settings

    picked = _slack_selection(alert, cfg or config.get(), force)
    if picked is None:
        return ""
    base_url = getattr(settings, "PUBLIC_BASE_URL", "").rstrip("/")
    lines = [f"*Inside now* (as of {_local(picked['as_of'])}):"]
    lines += [slack_line(r, base_url, mentions) for r in picked["rows"]]
    if picked["more"]:
        lines.append(f"…and {picked['more']} more (open the alert on the map to see them all)")
    lines += [slack_line(r, base_url) for r in picked["fcc"]]
    if picked["fcc_rest"]:
        lines.append(_fcc_rest_line(picked["fcc"], picked["fcc_rest"]))
    text = "\n".join(lines)
    return text if len(text) <= 2900 else text[:2899].rsplit("\n", 1)[0] + "\n…"


def _md(text):
    """Text safe in a Markdown table cell."""
    out = str(text or "").replace("\\", "\\\\").replace("|", "\\|")
    for ch in "*_[]`<>":
        out = out.replace(ch, "\\" + ch)
    return " ".join(out.split()) or "—"


def slack_table(alert, cfg=None, force=False):
    """The same as slack_text, as a Markdown table for Slack's markdown block (owner request
    2026-12-19): Name, Callsigns, Location from, As of. "" when there's nothing to list."""
    from django.conf import settings

    picked = _slack_selection(alert, cfg or config.get(), force)
    if picked is None:
        return ""
    base_url = getattr(settings, "PUBLIC_BASE_URL", "").rstrip("/")
    lines = [f"**Inside now** (as of {_local(picked['as_of'])})", "",
             "| Name | Callsigns | Location from | As of |", "|---|---|---|---|"]  # fmt: skip
    for r in picked["rows"] + picked["fcc"]:
        name = _md(r["name"])
        if r["user_id"] and base_url:
            name = f"[{name}]({base_url}{reverse('person', args=[r['user_id']])})"
        icon = {"list": "📍 ", "home_place": "🏠 ", "work_place": "💼 "}.get(r["source"], "")
        if r["source"] == "list":
            source = f"Place list: {_md(r['where'])}"
        elif r["kind"] == "place":
            source = f"{_md(r['where'])} (saved place)"
        else:
            source = _md(r["source_label"])
        when = _local(r["at"]) if r["at"] else "—"
        lines.append(f"| {icon}{name} | {_md(', '.join(r['calls']))} | {source} | {when} |")
    tail = []
    if picked["more"]:
        tail.append(f"…and {picked['more']} more (open the alert on the map to see them all)")
    if picked["fcc_rest"]:
        tail.append(_fcc_rest_line(picked["fcc"], picked["fcc_rest"]))
    if tail:
        lines += ["", *tail]
    text = "\n".join(lines)
    # Slack allows 12,000 characters of markdown blocks in a message.
    return text if len(text) <= 11000 else text[:10999].rsplit("\n", 1)[0] + "\n…"
