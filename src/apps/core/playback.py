"""Map playback (FR-98, FR-99, FR-100; owner request 2026-12-16): radar, alerts and storm
reports over a chosen past window, for the live map's time slider (static/js/playback.js).

- **Alerts (FR-99)**: what was actually in effect at each moment, from the alert history
  (FR-38): each CAP message (alerts_alert_version) applies from when it was sent (or its
  effective time, if later) until the next message, or its own expiry if sooner; a Cancel,
  or a VTEC action of CAN / EXP / UPG on every event in it, ends the alert. Each alert comes
  back as a list of intervals with the polygon in effect; a polygon that didn't change is
  sent once.
- **Reports (FR-100)**: storm reports and NWS LSRs observed in the window, as the live map
  draws them; the map keeps each on screen for at least 5 s of playback.
- **Radar**: one frame per time step. The national mosaic from the Iowa Environmental
  Mesonet's archive (every 5 or 10 minutes; no second source keeps history); a single
  radar from IEM's archive of that site's scans, else NOAA's Level II archive on AWS
  (decoded here, one volume per 10 minutes at most). Config → Map → Playback sets the order.

Wider-reach alerts (outside the selected CWAs) are a live snapshot only, so they aren't in
playback.
"""

import hashlib
import logging
from datetime import UTC, datetime, timedelta

import httpx
from django.conf import settings
from django.db.models import Q
from django.urls import reverse

from .models import SiteSetting

logger = logging.getLogger(__name__)

KEY = "map.playback"
DEFAULTS = {
    "max_hours": 24,  # longest window
    "max_days": 30,  # how far back (0 = no limit)
    "radar": "iem_l2",  # iem_l2 | iem | l2 | off
    "step": 5,  # minutes between mosaic frames
}
MAX_HOURS_CHOICES = [6, 12, 24, 48]
MAX_DAYS_CHOICES = [7, 30, 90, 0]
RADAR_CHOICES = [
    ("iem_l2", "Iowa Environmental Mesonet archive, then NOAA Level II (single radar)"),
    ("iem", "Iowa Environmental Mesonet archive only"),
    ("l2", "NOAA Level II archive only (single radar; no mosaic)"),
    ("off", "No radar in playback"),
]
STEP_CHOICES = [5, 10]
WINDOW_PRESETS = [1, 3, 6, 12, 24]
MAX_FRAMES = 300
L2_STEP = timedelta(minutes=10)
# The radar products the map offers → Level II moments (apps.alerts.radar).
L2_MOMENTS = {"N0B": "REF", "N0U": "VEL", "N0S": "VEL", "N0C": "RHO", "N0X": "ZDR"}
IEM_PRODUCTS = {"N0B", "N0U", "N0S"}
VTEC_ENDS = {"CAN", "EXP", "UPG"}


class PlaybackProblem(ValueError):
    """Something wrong with the request; the message is shown on the map."""


def get():
    row = SiteSetting.read(KEY)
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["max_hours"] not in MAX_HOURS_CHOICES:
        value["max_hours"] = DEFAULTS["max_hours"]
    if value["max_days"] not in MAX_DAYS_CHOICES:
        value["max_days"] = DEFAULTS["max_days"]
    if value["radar"] not in dict(RADAR_CHOICES):
        value["radar"] = DEFAULTS["radar"]
    if value["step"] not in STEP_CHOICES:
        value["step"] = DEFAULTS["step"]
    return value


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return get()


def window(start, end, now=None, cfg=None):
    """Check a window against Config's limits; returns (start, end) as aware UTC datetimes."""
    cfg = cfg or get()
    now = now or datetime.now(UTC)
    if start is None or end is None or end <= start:
        raise PlaybackProblem("Choose a start and an end.")
    end = min(end, now)
    if end <= start:
        raise PlaybackProblem("That window is in the future.")
    if end - start > timedelta(hours=cfg["max_hours"]):
        raise PlaybackProblem(f"Play back at most {cfg['max_hours']} hours at a time.")
    if cfg["max_days"] and start < now - timedelta(days=cfg["max_days"]):
        raise PlaybackProblem(f"Playback goes back at most {cfg['max_days']} days.")
    return start, end


def _iso(when):
    return when.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# --- alerts (FR-99) -----------------------------------------------------------------------


def _ends_alert(version):
    if version.message_type == "Cancel":
        return True
    actions = []
    for line in version.vtec or []:
        parts = line.strip("/").split(".")
        if len(parts) > 1:
            actions.append(parts[1])
    return bool(actions) and all(a in VTEC_ENDS for a in actions)


def _zone_key(version):
    return tuple(sorted(set(version.affected_zones or ())))


def _version_geom(version, unions):
    """The version's polygon, else the union of its zones (unions: from zones_unions)."""
    if version.geom is not None:
        return version.geom
    return unions.get(_zone_key(version))


def alert_intervals(start, end):
    """{"alerts": [{id, event, …, "intervals": [{from, to, g, headline, status}]}],
    "geometries": {g: geojson}} for alerts in effect at any time in [start, end]."""
    from apps.alerts.models import Alert, AlertVersion

    from .mapdata import _geometry, alert_sig, alert_style

    candidates = (
        Alert.objects.filter(first_sent_at__lte=end)
        .filter(
            Q(expires_at__gte=start)
            | Q(ends_at__gte=start)
            | Q(last_sent_at__gte=start)
            | (Q(expires_at__isnull=True) & Q(ends_at__isnull=True))
        )
        .filter(Q(office__isnull=True) | Q(office__is_selected=True))
        .select_related("event_type", "office")
    )
    alerts = {a.pk: a for a in candidates}
    versions = {}
    for v in (
        AlertVersion.objects.filter(alert_id__in=list(alerts), sent_at__lte=end)
        .defer("description", "instruction", "raw", "references")
        .order_by("alert_id", "sent_at", "id")
    ):
        versions.setdefault(v.alert_id, []).append(v)
    storm_based = set(
        AlertVersion.objects.filter(alert_id__in=list(alerts))
        .filter(Q(raw__has_key="geometry") & ~Q(raw__geometry=None))
        .values_list("alert_id", flat=True)
        .distinct()
    )
    # Zone-based versions' shapes, all in one query (versions of an alert mostly share them).
    from apps.alerts.offices import zones_unions

    unions = zones_unions(
        _zone_key(v) for rows in versions.values() for v in rows if v.geom is None
    )
    geometries, by_wkt = {}, {}
    out = []
    for pk, rows in versions.items():
        alert = alerts[pk]
        intervals = []
        for i, v in enumerate(rows):
            begin = max(v.sent_at, v.effective_at or v.sent_at)
            stop = rows[i + 1].sent_at if i + 1 < len(rows) else None
            own_end = v.expires_at or v.ends_at
            if own_end and (stop is None or own_end < stop):
                stop = own_end
            if _ends_alert(v) or (stop is not None and stop <= begin):
                continue
            if begin > end or (stop is not None and stop < start):
                continue
            geom = _version_geom(v, unions)
            if geom is None:
                continue
            wkt = hashlib.sha1(geom.wkb).hexdigest()  # noqa: S324  (a cache key)
            if wkt not in by_wkt:
                by_wkt[wkt] = str(len(geometries))
                geometries[by_wkt[wkt]] = _geometry(geom)
            g = by_wkt[wkt]
            if intervals and intervals[-1]["g"] == g and intervals[-1]["to"] == _iso(begin):
                intervals[-1]["to"] = _iso(stop) if stop else None  # the same: one interval
                continue
            intervals.append({
                "from": _iso(begin), "to": _iso(stop) if stop else None, "g": g,
                "headline": v.headline or alert.headline,
                "expires": _iso(v.ends_at or v.expires_at) if (v.ends_at or v.expires_at) else None,
            })  # fmt: skip
        if not intervals:
            continue
        alert.storm_based = pk in storm_based
        event = alert.event_type
        out.append({
            "id": alert.pk,
            "event": event.name,
            "sig": alert_sig(alert),
            "emoji": event.emoji,
            "priority": event.priority if event.priority is not None else 999,
            "office": alert.office_id or "",
            "area": alert.area_desc,
            **alert_style(alert),
            "intervals": intervals,
        })  # fmt: skip
    out.sort(key=lambda a: a["priority"])
    return {"alerts": out, "geometries": geometries}


# --- reports (FR-100) ---------------------------------------------------------------------


def reports(start, end, report_filter=None, viewer=None):
    from apps.reports import feed
    from apps.uls.verify import flag_bad

    from .mapdata import add_reporters, item_feature

    features = [
        item_feature(i)
        for i in feed.items(report_filter, since=start, until=end, limit=2000)
        if i["lat"] is not None
    ]
    if viewer is not None:
        from apps.accounts.sharing import Viewer

        add_reporters(features, Viewer(viewer))
    flag_bad([f["properties"] for f in features])
    features.sort(key=lambda f: f["properties"]["observed"] or "")
    return {"type": "FeatureCollection", "features": features}


# --- radar --------------------------------------------------------------------------------


def _floor(when, minutes):
    when = when.astimezone(UTC).replace(second=0, microsecond=0)
    return when - timedelta(minutes=when.minute % minutes)


def _mosaic_frames(start, end, step):
    base = settings.RADAR_TILE_BASE
    frames, t = [], _floor(start, step)
    if t < start:
        t += timedelta(minutes=step)
    while t <= end and len(frames) < MAX_FRAMES:
        frames.append({
            "time": _iso(t),
            "url": f"{base}/ridge::USCOMP-N0Q-{t:%Y%m%d%H%M}/{{z}}/{{x}}/{{y}}.png",
        })  # fmt: skip
        t += timedelta(minutes=step)
    return frames


def _thin(frames, minimum):
    """At most one frame per `minimum` (timedelta), keeping the first of each."""
    out, last = [], None
    for f in frames:
        when = datetime.fromisoformat(f["time"].replace("Z", "+00:00"))
        if last is None or when - last >= minimum:
            out.append(f)
            last = when
    return out[:MAX_FRAMES]


def _iem_site_frames(site, product, start, end, step):
    from apps.alerts.radar import _get_json

    scans = _get_json(
        "/json/radar.py",
        {
            "operation": "list", "radar": site, "product": product,
            "start": start.strftime("%Y-%m-%dT%H:%MZ"), "end": end.strftime("%Y-%m-%dT%H:%MZ"),
        },
    ).get("scans", [])  # fmt: skip
    base = settings.RADAR_TILE_BASE
    frames = []
    for scan in scans:
        try:
            when = datetime.strptime(scan["ts"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
        except (KeyError, ValueError):
            continue
        frames.append({
            "time": _iso(when),
            "url": f"{base}/ridge::{site}-{product}-{when:%Y%m%d%H%M}/{{z}}/{{x}}/{{y}}.png",
        })  # fmt: skip
    return _thin(frames, timedelta(minutes=step) - timedelta(seconds=30))


def l2_archive_keys(site, start, end):
    """NOAA's Level II archive files for a radar in [start, end]: [(when, key)]."""
    from apps.alerts.radar import _s3_list, icao

    base, radar = settings.LEVEL2_ARCHIVE_BASE, icao(site)
    out = []
    day = start.date()
    while day <= end.date():
        listed, _ = _s3_list(base, f"{day:%Y/%m/%d}/{radar}/")
        for key in listed:
            name = key.rsplit("/", 1)[-1]
            if name.endswith("_MDM"):
                continue
            try:
                when = datetime.strptime(name[4:19], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
            except ValueError:
                continue
            if start <= when <= end:
                out.append((when, key))
        day += timedelta(days=1)
    return sorted(out)


def _l2_frames(site, product, start, end):
    moment = L2_MOMENTS[product]
    frames = []
    for when, key in l2_archive_keys(site, start, end):
        stamp = when.strftime("%Y%m%d-%H%M%S")
        tile = reverse("map-radar-l2-tile", args=[site, stamp, moment, 0, 0, 0])
        frames.append({
            "time": _iso(when),
            "url": tile.rsplit("/0/0/0.png", 1)[0] + "/{z}/{x}/{y}.png",
            "prepare": reverse("map-playback-l2") + f"?site={site}&key={key}&moment={moment}",
            "maxNativeZoom": 12,
        })  # fmt: skip
    return _thin(frames, L2_STEP - timedelta(seconds=30))


def radar_frames(product, site, start, end, cfg=None):
    """{"frames": [...], "source", "label", "attribution"} or {"error"}."""
    from apps.alerts import radar

    cfg = cfg or get()
    if cfg["radar"] == "off":
        return {"error": "Radar isn't part of playback on this site."}
    if product not in radar.MAP_PRODUCTS:
        product = "mosaic"
    single = radar.MAP_PRODUCTS[product]["site"]
    if single:
        site = radar.valid_site(site)
        if site is None:
            return {"error": "Pick a radar site for this product."}
    order = {"iem_l2": ["iem", "l2"], "iem": ["iem"], "l2": ["l2"]}[cfg["radar"]]
    problems = []
    for source in order:
        try:
            if source == "iem":
                if not single:
                    frames = _mosaic_frames(start, end, cfg["step"])
                elif product in IEM_PRODUCTS:
                    frames = _iem_site_frames(site, product, start, end, cfg["step"])
                else:
                    continue
                label, attribution = (
                    "Iowa Environmental Mesonet archive",
                    "Radar: Iowa Environmental Mesonet / NWS NEXRAD",
                )
            else:
                if not single:
                    problems.append("NOAA's Level II archive has no mosaic")
                    continue
                frames = _l2_frames(site, product, start, end)
                label, attribution = (
                    "NOAA Level II archive",
                    "Radar: NOAA NEXRAD Level II (Unidata / AWS)",
                )
        except (httpx.HTTPError, ValueError) as exc:
            logger.info("Playback radar %s %s %s: %s", source, product, site, exc)
            problems.append(f"{source} unavailable")
            continue
        if frames:
            name = radar.MAP_PRODUCTS[product]["label"]
            where = f"{radar.icao(site)} " if single else ""
            return {
                "frames": frames, "source": source, "label": label, "attribution": attribution,
                "caption": f"{where}{name}", "product": product, "site": site or "",
            }  # fmt: skip
        problems.append(f"no {source} scans in this window")
    return {"error": "No radar for this window (" + "; ".join(problems) + ")."}


def prepare_l2(site, key, moment):
    """Decode one archive volume's lowest tilt so its tiles can be drawn. True when ready."""
    from apps.alerts import radar

    stamp = None
    name = key.rsplit("/", 1)[-1]
    try:
        when = datetime.strptime(name[4:19], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
        stamp = when.strftime("%Y%m%d-%H%M%S")
    except ValueError:
        return False
    if radar.l2_cached_sweep(site, stamp, moment) is not None:
        return True
    raw = [
        radar._archive_get(
            f"{settings.LEVEL2_ARCHIVE_BASE}/{key}", detail="Level II archive"
        ).content
    ]
    pending = f"radar:l2pending:{radar.icao(site)}:{stamp}:file:{moment}"
    return radar._l2_decode(site, stamp, moment, raw, pending) is not None
