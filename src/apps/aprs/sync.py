"""Keeps the APRS monitor in step with Config → APRS (FR-169).

The app pushes its settings to the monitor: the area (the selected CWAs plus the margin),
what to keep and for how long, and Measure only. That happens on every save and on the
"aprs" poll (Config → Polling, every 5 minutes by default), so a monitor that restarted or
missed a save catches up. Each push carries a version (a hash of the settings), and the
monitor's reply says which version it applied, so Config can show "In sync". The monitor's
status comes back the same way and is kept in redis for the Config page and Status.
"""

import hashlib
import json
import logging
import math

import redis
from django.conf import settings
from django.contrib.gis.geos import MultiPolygon
from django.utils import timezone

from apps.core import status

from . import client, config, live, messages

logger = logging.getLogger(__name__)

FEED = "aprs"
STATE_KEY = "sss:aprs:state"
SIMPLIFY_DEGREES = 0.01  # about 1 km: plenty for an area filter


def area(margin_km):
    """The selected CWAs plus the margin, simplified, as GeoJSON (None if none selected)."""
    from apps.alerts import conditions

    shape = conditions.area()
    if shape is None:
        return None
    shape = shape.clone()
    shape.srid = shape.srid or 4326
    if margin_km:
        # Web Mercator stretches distances by 1/cos(latitude); scale the margin to match.
        lat = shape.centroid.y
        metres = margin_km * 1000 / max(math.cos(math.radians(lat)), 0.2)
        mercator = shape.transform(3857, clone=True)
        shape = mercator.buffer(metres, quadsegs=4).transform(4326, clone=True)
    shape = shape.simplify(SIMPLIFY_DEGREES, preserve_topology=True)
    if shape.geom_type == "Polygon":
        shape = MultiPolygon(shape, srid=4326)
    return json.loads(shape.geojson)


RECONNECT_GRACE = 180  # seconds since the last packet before a drop counts as a problem


def _recent(iso):
    from django.utils.dateparse import parse_datetime

    when = parse_datetime(iso or "")
    return bool(when and (timezone.now() - when).total_seconds() < RECONNECT_GRACE)


def body(cfg=None):
    cfg = cfg or config.get()
    out = {
        "area": area(cfg["margin_km"]) if cfg["enabled"] else None,
        "margin_km": cfg["margin_km"],
        "history": cfg["history"],
        "store": cfg["store"],
        "retention_hours": cfg["retention_hours"],
        "idle_seconds": cfg["idle_seconds"],
        "measure_only": cfg["measure_only"],
        "follow": live.follow_list(cfg),
        **messages.monitor_lists(cfg),
        "weather": cfg["weather"],
        "telemetry": cfg["telemetry"],
        "power": {
            "signals": cfg["power"]["signals"],
            "voltage_drop": cfg["power"]["voltage_drop"],
            "min_cluster": cfg["power"]["min_cluster"],
            "silence_multiple": cfg["power"]["silence_multiple"],
            "keywords": [k.strip() for k in cfg["power"]["keywords"].split(",") if k.strip()],
            "always_watch": cfg["power"]["always_watch"].split(),
        },
    }
    digest = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]
    return {"version": digest, **out}


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def _remember(value):
    try:
        _redis().set(STATE_KEY, json.dumps(value), ex=3600)
    except redis.RedisError:
        logger.info("Couldn't keep the APRS monitor state in redis")


def state():
    """The last sync's result: {version, applied_version, status, error, synced_at}."""
    try:
        raw = _redis().get(STATE_KEY)
    except redis.RedisError:
        raw = None
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def sync():
    """Push the settings and read the monitor's status. Returns the state kept."""
    cfg = config.get()
    now = timezone.now().isoformat()
    if not client.configured():
        detail = (
            "Not configured: set APRS_MONITOR_URL and APRS_MONITOR_KEY"
            if cfg["enabled"]
            else "Off (Config → APRS)"
        )
        status.set_feed(FEED, not cfg["enabled"], detail)
        value = {"error": detail, "configured": False, "synced_at": now}
        _remember(value)
        return value
    payload = body(cfg)
    value = {"version": payload["version"], "configured": True, "synced_at": now}
    try:
        reply = client.put_config(payload) or {}
        value["applied_version"] = reply.get("applied_version")
        value["limits"] = reply.get("limits") or {}
        value["status"] = client.get("/v1/status") or {}
    except client.MonitorUnavailable as exc:
        value["error"] = str(exc)
        status.set_feed(FEED, False, str(exc)[:200])
        _remember(value)
        return value
    mon = value["status"]
    if not cfg["enabled"]:
        detail, ok = "Off (Config → APRS); monitor reachable", True
    elif not mon.get("connected") and _recent(mon.get("last_packet_at")):
        # A drop the monitor is already reconnecting from (servers close connections now
        # and then): not a problem unless it lasts.
        detail, ok = f"Reconnecting to APRS-IS: {mon.get('detail', '')}", True
    elif not mon.get("connected"):
        detail, ok = f"Monitor not connected to APRS-IS: {mon.get('detail', '')}", False
    else:
        mode = "Measure only" if cfg["measure_only"] else f"{mon.get('stations', 0)} stations"
        rate = mon.get("site_packets_per_second", 0)
        detail, ok = f"Connected · {rate} packets/s in our area · {mode}", True
    status.set_feed(FEED, ok, detail)
    _remember(value)
    return value
