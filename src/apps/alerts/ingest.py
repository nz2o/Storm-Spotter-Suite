"""Alert ingest: api.weather.gov /alerts/active -> alerts_alert + alerts_alert_version.

One poll covers every selected CWA: the API filters by state, never by office, so the
query is the union of the selected offices' states and features are then kept only when
their VTEC office (or AWIPS id suffix) is a selected CWA.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core import status
from apps.slack.models import RelayStream

from . import vtec as vtec_mod
from .models import Alert, AlertVersion, EventType, Office
from .offices import ensure_zone_geometries, to_multipolygon, zone_paths_from, zones_union

logger = logging.getLogger(__name__)

MESSAGE_TYPES = {"Alert", "Update", "Cancel"}


@dataclass(frozen=True)
class AlertChange:
    """An alert whose current state changed; the relay decides what (if anything) to post."""

    alert_id: int
    version_id: int
    expiring: bool = False


def _dt(value):
    return parse_datetime(value) if value else None


def _office_of(props, vtecs):
    if vtecs:
        return vtecs[0].wfo
    awips = (props.get("parameters", {}).get("AWIPSidentifier") or [""])[0]
    return awips[-3:] if len(awips) >= 6 else ""


def content_hash(props, geom):
    """Hash of what a Slack reader sees; an unchanged hash means nothing to repost."""
    relevant = {
        "event": props.get("event"),
        "headline": (props.get("parameters", {}).get("NWSheadline") or [props.get("headline")])[0],
        "area": props.get("areaDesc"),
        "expires": props.get("expires"),
        "ends": props.get("ends"),
        "description": props.get("description"),
        "instruction": props.get("instruction"),
        "geom": geom.wkt if geom is not None else sorted(props.get("geocode", {}).get("UGC", [])),
    }
    return hashlib.sha256(json.dumps(relevant, sort_keys=True, default=str).encode()).hexdigest()


def _resolve_vtec_alert_key(primary, sent):
    if primary.begins is not None:
        return primary.event_key(primary.begins.year)
    # Continuing events often omit the begin time; an event can span New Year.
    for year in (sent.year, sent.year - 1):
        key = primary.event_key(year)
        if Alert.objects.filter(event_key=key).exists():
            return key
    return primary.event_key(sent.year)


def _resolve_plain_alert(props):
    """Non-VTEC alerts (e.g. Special Weather Statement): follow CAP references, else new."""
    for ref in props.get("references", []):
        version = AlertVersion.objects.filter(cap_id=ref.get("identifier")).select_related("alert")
        if version:
            return version[0].alert.event_key
    return props["id"]


def _status_after(props, primary):
    if props.get("messageType") == "Cancel" or (primary and primary.action in ("CAN", "UPG")):
        return Alert.Status.CANCELLED
    if primary and primary.action == "EXP":
        return Alert.Status.EXPIRED
    return Alert.Status.ACTIVE


def find_twin(alert_or_key, vtec_strings, sent, source):
    """The other feed's copy of this message (see apps.alerts.nwws), or None."""
    from .nwws import TWIN_WINDOW

    primary = vtec_mod.primary(vtec_mod.parse_all(vtec_strings))
    if primary is None:
        return None
    raw = next((v for v in vtec_strings if vtec_mod.parse(v) == primary), None)
    lookup = (
        {"alert": alert_or_key}
        if isinstance(alert_or_key, Alert)
        else {"alert__event_key": alert_or_key}
    )
    candidates = AlertVersion.objects.filter(
        **lookup,
        source=AlertVersion.Source.NWWS
        if source == AlertVersion.Source.API
        else AlertVersion.Source.API,
        vtec__contains=[raw],
        sent_at__gte=sent - TWIN_WINDOW,
        sent_at__lte=sent + TWIN_WINDOW,
    ).defer("raw")
    # Two statements minutes apart can carry the same VTEC string: take the closest in time.
    return min(
        candidates, key=lambda v: (abs((v.sent_at - sent).total_seconds()), -v.id), default=None
    )


@transaction.atomic
def process_feature(feature, selected_offices, client, now, source="api"):
    props = feature.get("properties", {})
    cap_id = props.get("id")
    if not cap_id or props.get("messageType") not in MESSAGE_TYPES:
        return []
    if props.get("status") != "Actual":
        return []
    vtecs = vtec_mod.parse_all(props.get("parameters", {}).get("VTEC"))
    office_code = _office_of(props, vtecs)
    if office_code not in selected_offices:
        return []
    if AlertVersion.objects.filter(cap_id=cap_id).exists():
        return []

    sent = _dt(props.get("sent")) or now
    primary = vtec_mod.primary(vtecs)
    event_type, _ = EventType.objects.get_or_create(
        name=props.get("event") or "Unknown",
        defaults={
            "phenomenon": primary.phenomenon if primary else "",
            "significance": primary.significance if primary else "",
        },
    )
    key = _resolve_vtec_alert_key(primary, sent) if primary else _resolve_plain_alert(props)
    vtec_strings = props.get("parameters", {}).get("VTEC") or []
    twin = find_twin(key, vtec_strings, sent, source) if primary else None
    if twin is not None and source == AlertVersion.Source.NWWS:
        return []  # the API already brought this message

    zones = props.get("geocode", {}).get("UGC", []) or []
    geom = to_multipolygon(feature.get("geometry"))
    if geom is None and zones:
        ensure_zone_geometries(zones, client, zone_paths_from(props))
        geom = zones_union(zones)

    headline = (props.get("parameters", {}).get("NWSheadline") or [props.get("headline") or ""])[0]
    ends = _dt(props.get("ends")) or (primary.ends if primary else None)
    alert, created = Alert.objects.get_or_create(
        event_key=key,
        defaults={
            "office_id": office_code,
            "event_type": event_type,
            "vtec_phenomenon": primary.phenomenon if primary else "",
            "vtec_significance": primary.significance if primary else "",
            "vtec_etn": primary.etn if primary else None,
            "vtec_year": int(key.rsplit(".", 1)[-1]) if primary else None,
            "first_sent_at": sent,
            "last_sent_at": sent,
        },
    )
    version = AlertVersion.objects.create(
        alert=alert,
        sent_at=sent,
        cap_id=cap_id,
        message_type=props["messageType"],
        effective_at=_dt(props.get("effective")),
        onset_at=_dt(props.get("onset")),
        expires_at=_dt(props.get("expires")),
        ends_at=_dt(props.get("ends")),
        severity=(props.get("severity") or "")[:10],
        certainty=(props.get("certainty") or "")[:10],
        urgency=(props.get("urgency") or "")[:10],
        headline=headline,
        description=props.get("description") or "",
        instruction=props.get("instruction") or "",
        area_desc=props.get("areaDesc") or "",
        geom=geom,
        affected_zones=zones,
        vtec=props.get("parameters", {}).get("VTEC") or [],
        references=props.get("references") or [],
        content_sha256=content_hash(props, geom),
        raw=feature,
        received_at=now,
        source=source,
    )

    changes = []
    # A late-arriving older message is stored but doesn't change the current state. The
    # API copy of the NWWS message that is current replaces it (fuller text, CAP id), and
    # so do the other segments of the message that is current (see _sibling_state).
    latest = alert.latest_version if not created else None
    sibling_of_current = (
        latest is not None and latest.sent_at == sent and latest.source == version.source
    )
    if (
        created
        or sent >= alert.last_sent_at
        or (twin and alert.latest_version_id == twin.id)
        or sibling_of_current
    ):
        status_now = _status_after(props, primary)
        area, expires = version.area_desc, version.expires_at
        if primary is not None:
            combined = _sibling_state(alert, version, primary)
            if combined is not None:
                status_now, geom, area, zones_all, expires, ends = combined
                version.content_sha256 = content_hash(
                    {**props, "areaDesc": area, "geocode": {"UGC": zones_all}}, geom
                )
                version.save(update_fields=["content_sha256"])
        alert.event_type = event_type
        alert.status = status_now
        alert.headline = headline
        alert.area_desc = area
        alert.geom = geom or alert.geom
        alert.last_sent_at = max(sent, alert.last_sent_at)
        alert.first_sent_at = min(alert.first_sent_at, sent)
        alert.expires_at = expires
        alert.ends_at = ends
        alert.latest_version = version
        alert.save()
        changes.append(AlertChange(alert.id, version.id))

    # Other events this message ends, e.g. the watch named by an UPG alongside a NEW warning.
    for other in vtecs:
        if other is primary or not other.is_terminal:
            continue
        for year in (sent.year, sent.year - 1):
            ended = Alert.objects.filter(
                event_key=other.event_key(year), status=Alert.Status.ACTIVE
            ).first()
            if ended and _continued_by_sibling(ended, sent, version.source):
                break  # another segment of this message carries it on for other zones
            if ended:
                ended.status = (
                    Alert.Status.EXPIRED if other.action == "EXP" else Alert.Status.CANCELLED
                )
                ended.save(update_fields=["status"])
                changes.append(AlertChange(ended.id, version.id))
                break
    return changes


def _same_event(vtec, alert):
    return f"{vtec.office}.{vtec.phenomenon}.{vtec.significance}.{vtec.etn:04d}" == (
        alert.warning_id
    )


def _segment_live(version, alert):
    """Does this stored message keep the alert's event going (for its zones)?"""
    if version.message_type == "Cancel":
        return False
    mine = [v for v in vtec_mod.parse_all(version.vtec) if _same_event(v, alert)]
    return bool(mine) and not all(v.is_terminal for v in mine)


def _continued_by_sibling(alert, sent, source):
    siblings = alert.versions.filter(sent_at=sent, source=source).only("message_type", "vtec")
    return any(_segment_live(v, alert) for v in siblings)


def _sibling_state(alert, version, primary):
    """One NWS product often splits an event into segments, one per group of zones with
    the same wording (a Winter Weather Advisory for 21 zones in three segments), and
    api.weather.gov publishes each segment as its own CAP message with the same sent time.
    The event's current state is all of them together: the area is the union of the
    segments that continue it, and it ends only when none does. Returns (status, geom,
    area_desc, zones, expires, ends) when there are siblings, else None."""
    siblings = list(
        alert.versions.filter(sent_at=version.sent_at, source=version.source).order_by("id")
    )
    if len(siblings) < 2:
        return None
    live = [v for v in siblings if _segment_live(v, alert)]
    parts = live or siblings
    geoms = [v.geom for v in parts if v.geom is not None]
    geom = None
    if geoms:
        merged = geoms[0]
        for other in geoms[1:]:
            merged = merged.union(other)
        geom = to_multipolygon(merged)
    zones = list(dict.fromkeys(z for v in parts for z in (v.affected_zones or [])))
    areas = list(dict.fromkeys(a.strip() for v in parts for a in (v.area_desc or "").split(";")))
    expires = max((v.expires_at for v in parts if v.expires_at), default=version.expires_at)
    ends = max((v.ends_at for v in parts if v.ends_at), default=None) or primary.ends
    if live:
        status_now = Alert.Status.ACTIVE
    else:
        status_now = _status_after({"messageType": version.message_type}, primary)
    return status_now, geom, "; ".join(a for a in areas if a), zones, expires, ends


def _check_downtime(now):
    last_ok = status.alerts_last_ok()
    threshold = timedelta(minutes=settings.RELAY_DOWNTIME_MINUTES)
    if last_ok and now - last_ok > threshold:
        streams = RelayStream.objects.filter(is_enabled=True)
        count = streams.update(baseline_at=now)
        if count:
            status.add_event(
                f"Alert polling was down for {now - last_ok}; {count} enabled stream(s) "
                "re-baselined, so changes from the outage were not auto-posted. Use "
                "'Post all active now' if needed.",
                now=now,
            )


def ingest_alerts(client, now=None):
    now = now or timezone.now()
    offices = list(Office.objects.filter(is_selected=True))
    if not offices:
        status.set_feed("alerts", False, "No CWAs selected", now=now)
        return []
    states = sorted({state for office in offices for state in office.states})
    selected = {office.code for office in offices}
    from . import wide

    map_reach = wide.reach()

    _check_downtime(now)
    # Nationwide map: one request for every US alert (only the selected CWAs' are kept as
    # alerts; the rest feed the map-only snapshot, see apps.alerts.wide).
    params = {} if map_reach == "national" else {"area": ",".join(states)}
    data = client.get_json("/alerts/active", params, use_etag=True)
    status.set_alerts_last_ok(now)
    if data is None:
        if map_reach != "cwas":
            wide.keep()  # nothing changed: keep the map snapshot alive
        status.set_feed("alerts", True, "Unchanged (ETag)", now=now)
        return []

    changes = []
    features = data.get("features", [])
    mine = 0
    for feature in features:
        props = feature.get("properties", {})
        vtecs = vtec_mod.parse_all(props.get("parameters", {}).get("VTEC"))
        if _office_of(props, vtecs) in selected:
            mine += 1
        try:
            changes.extend(process_feature(feature, selected, client, now))
        except Exception:
            logger.exception("Failed to ingest alert %s", feature.get("id"))
    if map_reach != "cwas":
        try:
            wide.update_snapshot(features, selected, client, now)
        except Exception:
            logger.exception("Updating the wide map snapshot failed")
    # The API can only filter by state, so the first count includes neighbouring offices'
    # alerts for the same states; only the selected CWAs' alerts are kept.
    status.set_feed(
        "alerts",
        True,
        f"{len(features)} active in {'the US' if not params else ','.join(states)} "
        f"(all offices); {mine} from your CWAs "
        f"({','.join(sorted(selected))}); {len(changes)} changed",
        now=now,
    )
    return changes


def expire_alerts(now=None):
    """Mark active alerts past their end time as expired."""
    now = now or timezone.now()
    due = Alert.with_tests.annotate(end=Coalesce("ends_at", "expires_at")).filter(
        Q(status=Alert.Status.ACTIVE) & Q(end__lt=now)
    )
    changes = []
    for alert in due:
        alert.status = Alert.Status.EXPIRED
        alert.save(update_fields=["status"])
        if alert.latest_version_id and not alert.is_test:  # tests never reach the relay
            changes.append(AlertChange(alert.id, alert.latest_version_id, expiring=True))
    return changes
