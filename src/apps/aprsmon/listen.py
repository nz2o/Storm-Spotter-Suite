"""The APRS monitor's listener (FR-167, FR-170, FR-171): the `aprs-listen` service.

Stays connected to APRS-IS with the read-only passcode (-1). **Receive-only is a hard rule:**
the only lines ever written to the server are the login line and `#filter` updates, which
are server commands; nothing is transmitted, acknowledged or replied to.

Its filter is a bounding box per part of the sites' areas (each already including its margin;
the app adds it). Packets are parsed and classified as they arrive, counted for "What's in
the feed", and kept as each site's settings ask (the most any site asks for). Writes are
batched every few seconds. Housekeeping every few minutes creates and drops the hourly
history partitions, removes stations not heard within the retention period and enforces the
size cap: over it, history is dropped and only last positions are kept for 24 hours.

Processor holds the logic and never touches the socket, so tests feed it lines directly.
"""

import asyncio
import hashlib
import json
import logging
import math
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from django.contrib.gis.geos import Point
from django.db import close_old_connections, connection, transaction

from . import limits, partitions, power
from .classify import DEFAULT_STORE, station_kind
from .follow import Matcher
from .models import (
    HISTORY_MODES,
    HourCount,
    Message,
    Monitor,
    Recent,
    Site,
    Station,
    Telemetry,
    Weather,
    WeatherObs,
)
from .parse import parse

logger = logging.getLogger(__name__)

FLUSH_SECONDS = 5
SITES_SECONDS = 60
HOUSEKEEPING_SECONDS = 300
SILENCE_SECONDS = 120  # servers send a "#" keepalive every 20 s; this long with nothing = dead
STABLE_SECONDS = 60  # a session up this long was fine: reconnect after a drop without waiting long
DUPLICATE_SECONDS = 30
HISTORY_EVERY = timedelta(minutes=10)
HISTORY_MOVE_M = 50
MOVED_M = 500  # a "fixed" station seen this far from where it was is really moving
RECENT_LINES = 500
MAX_BOXES = 20
CAP_HOLD = timedelta(hours=24)
RANK = {"off": 0, "latest": 1, "full": 2}
VERSION = "storm-spotter-suite 0.1"


def _metres(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000 * math.asin(min(1, math.sqrt(a)))


def _hour(now):
    return now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


@dataclass
class SiteRule:
    """One site's area and what it wants kept."""

    id: int
    area: object  # GEOS geometry, prepared below
    measure_only: bool = True
    history: str = "full"
    store: dict = field(default_factory=dict)
    retention_hours: int = 72
    follow: Matcher = field(default_factory=Matcher)
    # APRS messages and bulletins (FR-175 to FR-177): messages to watched callsigns, to and
    # from people who opted in, and bulletins from senders in the area (or watched).
    watch: Matcher = field(default_factory=Matcher)
    msg_to: Matcher = field(default_factory=Matcher)
    msg_from: Matcher = field(default_factory=Matcher)
    bulletins: bool = False
    # Weather and telemetry (FR-178): weather off / latest / full; telemetry kept or not.
    weather: str = "latest"
    telemetry: bool = False
    power: dict = field(default_factory=lambda: power.settings({}))

    def __post_init__(self):
        self.prepared = self.area.prepared

    def contains(self, point):
        return self.prepared.intersects(point)

    def weather_mode(self):
        return "off" if self.measure_only else self.weather

    @property
    def stores(self):
        return not self.measure_only and self.history != "off"

    def mode(self, kind):
        if not self.stores:
            return "off"
        mode = self.store.get(kind, DEFAULT_STORE.get(kind, "latest"))
        if mode not in RANK:
            mode = "latest"
        if mode == "full" and self.history != "full":
            mode = "latest"
        return mode

    @classmethod
    def from_site(cls, site):
        config = site.config or {}
        history = config.get("history", "full")
        return cls(
            id=site.pk,
            area=site.area,
            measure_only=bool(config.get("measure_only", True)),
            history=history if history in HISTORY_MODES else "full",
            store=config.get("store") or {},
            retention_hours=int(config.get("retention_hours") or limits.max_retention_hours()),
            follow=Matcher(config.get("follow") or []),
            watch=Matcher(config.get("watch") or []),
            msg_to=Matcher((config.get("messages") or {}).get("to") or []),
            msg_from=Matcher((config.get("messages") or {}).get("from") or []),
            bulletins=bool(config.get("bulletins")),
            weather=config.get("weather") if config.get("weather") in RANK else "latest",
            telemetry=bool(config.get("telemetry")),
            power=power.settings(config),
        )


def load_sites():
    return [SiteRule.from_site(s) for s in Site.objects.exclude(area__isnull=True)]


def idle_seconds():
    """The idle check interval (Config → APRS, shortest any site asked for; limits.py)."""
    asked = [
        s.config.get("idle_seconds")
        for s in Site.objects.all()
        if isinstance(s.config, dict) and isinstance(s.config.get("idle_seconds"), int)
    ]
    return limits.idle_seconds(asked)


def build_filter(rules):
    """APRS-IS area filter: one a/N/W/S/E box per polygon of the union of the sites' areas."""
    shape = None
    for rule in rules:
        shape = rule.area if shape is None else shape.union(rule.area)
    if shape is None or shape.empty:
        return ""
    parts = [shape] if shape.geom_type == "Polygon" else list(shape)
    boxes = [p.extent for p in parts]
    if len(boxes) > MAX_BOXES:
        boxes = [shape.extent]

    def box(e):
        west, south, east, north = e
        return (
            f"a/{math.ceil(north * 100) / 100:.2f}/{math.floor(west * 100) / 100:.2f}/"
            f"{math.floor(south * 100) / 100:.2f}/{math.ceil(east * 100) / 100:.2f}"
        )

    terms = [box(e) for e in boxes]
    # Messages to watched callsigns and to people who opted in, from anywhere (g/: by
    # addressee); what people who opted in send (b/: by sender); bulletins (g/BLN*).
    to = sorted({t for r in rules for m in (r.watch, r.msg_to) for t in m.terms()})
    if any(r.bulletins for r in rules):
        to.append("BLN*")
    if to:
        terms.append("g/" + "/".join(to))
    senders = sorted({t for r in rules for t in r.msg_from.terms()})
    if senders:
        terms.append("b/" + "/".join(senders))
    return " ".join(terms)


def effective_retention(rules):
    wanted = [r.retention_hours for r in rules if r.stores]
    most = limits.max_retention_hours()
    return max(1, min(max(wanted) if wanted else most, most))


@dataclass
class _State:
    lat: float
    lon: float
    heard: datetime
    hist_at: datetime | None = None
    hist_lat: float | None = None
    hist_lon: float | None = None
    moved_at: datetime | None = None
    # The last history row actually written (hist_* above also count in Measure only).
    wrote_at: datetime | None = None
    wrote_lat: float | None = None
    wrote_lon: float | None = None
    wx_at: datetime | None = None  # the last weather history row (at most one per 10 min)
    kind: str = ""  # its station kind, from its last position
    learned: power.Learned = field(default_factory=power.Learned)  # FR-179

    def history_due(self, at, lat, lon, last_at, last_lat, last_lon):
        return (
            last_at is None
            or at - last_at >= HISTORY_EVERY
            or _metres(last_lat, last_lon, lat, lon) > HISTORY_MOVE_M
        )


@dataclass
class Batch:
    stations: dict
    history: list
    counts: dict
    deletes: set
    statuses: dict
    messages: dict
    weather: dict
    wx_obs: list
    telemetry: dict
    recent: list
    packets: int
    seconds: float
    last_packet_at: datetime | None


class Processor:
    def __init__(self, rules=(), capped=False):
        self.rules = list(rules)
        self.capped = capped
        self.cache = {}
        self.recent = deque(maxlen=RECENT_LINES)
        self.dupes = {}
        self.tdefs = {}  # telemetry definitions by station
        self.tvals = {}  # latest telemetry values by station
        self.gated = {}  # iGate -> {RF station: last passed on} (FR-179)
        self.last_seen = None  # the last packet of any kind
        self._reset()
        self.started = None

    def _reset(self):
        self.stations = {}
        self.history = []
        self.counts = {}
        self.deletes = set()
        self.statuses = {}
        self.messages = {}
        self.weather = {}
        self.wx_obs = []
        self.telemetry = {}
        self.packets = 0
        self.last_packet_at = None
        self.window_start = None

    def _duplicate(self, line, now):
        head, _, payload = line.partition(":")
        key = hashlib.blake2b(
            (head.split(">", 1)[0] + "\0" + payload).encode("utf-8", "replace"), digest_size=12
        ).digest()
        seen = self.dupes.get(key)
        self.dupes[key] = now
        return seen is not None and (now - seen).total_seconds() < DUPLICATE_SECONDS

    def feed(self, line, now):
        # Postgres can't store NUL in text or JSON, and some stations send it: one such line
        # failed every write (and stayed in Recent), so the listener kept reconnecting.
        line = (line or "").replace("\x00", "")
        if not line or line.startswith("#"):
            return
        if self.window_start is None:
            self.window_start = now
        if self._duplicate(line, now):
            return
        self.packets += 1
        self.last_packet_at = now
        p = parse(line)
        if p.kind in ("message", "bulletin"):
            self._text(p, now)
        name = p.station
        state = self.cache.get(name)
        if p.has_position:
            lat, lon = p.lat, p.lon
        elif state is not None:
            lat, lon = state.lat, state.lon
        else:
            lat = lon = None

        if lat is None:
            sites = []
        else:
            point = Point(lon, lat, srid=4326)
            sites = [r for r in self.rules if r.contains(point)]
            if not sites:  # inside the filter's box but outside every site's area
                return
        self.recent.append([line, [r.id for r in sites] or None])

        kind = station_kind(p)
        would_history = False
        if p.has_position and not p.killed:
            if state is None:
                state = self.cache[name] = _State(lat, lon, now)
            else:
                if p.ambiguity == 0 and _metres(state.lat, state.lon, lat, lon) > MOVED_M:
                    state.moved_at = now
                state.lat, state.lon, state.heard = lat, lon, now
            if state.moved_at and kind in ("fixed", "other"):
                kind = "moving"
            if state.history_due(now, lat, lon, state.hist_at, state.hist_lat, state.hist_lon):
                would_history = True
                state.hist_at, state.hist_lat, state.hist_lon = now, lat, lon

        if p.wx and lat is not None and sites:
            self._weather(name, p, lat, lon, sites, now)
        if p.telemetry or p.telemetry_def:
            self._telemetry(p, now)
        self.last_seen = now
        if not p.object_name:
            # Power and coverage signs (FR-179): learn this station's rhythm and supply.
            mine = self.cache.get(p.source)
            if mine is not None:
                if p.has_position:
                    mine.kind = kind
                keywords = {k for r in self.rules for k in r.power["keywords"]}
                power.observe(mine.learned, p, now, self.tdefs.get(p.source),
                              self.tvals.get(p.source), keywords)  # fmt: skip
            if p.via_rf and p.igate:
                self.gated.setdefault(p.igate, {})[p.source] = now

        hour = _hour(now)
        for site_id in [r.id for r in sites] or [None]:
            key = (hour, site_id, p.kind, kind, p.via_rf)
            n, hist, first = self.counts.get(key) or (0, 0, now)
            self.counts[key] = (n + 1, hist + (1 if would_history else 0), first)

        if p.killed:
            self.deletes.add(name)
            self.stations.pop(name, None)
            self.cache.pop(name, None)
            return
        if not p.has_position:
            if p.kind == "status" and p.text and state is not None:
                self.statuses[name] = p.text
            return
        mode = max((r.mode(kind) for r in sites), key=RANK.get, default="off")
        if mode == "full" and self.capped:
            mode = "latest"
        if mode == "off" and not p.object_name and any(r.follow.matches(name) for r in sites):
            mode = "latest"  # a followed callsign (FR-174): always kept, whatever the settings
        if mode == "off":
            return
        self.stations[name] = {
            "callsign": name[:9],
            "owner": p.source[:9] if p.object_name else "",
            "lat": lat,
            "lon": lon,
            "kind": kind,
            "packet_kind": p.kind,
            "symbol": (p.symbol_table + p.symbol_code)[:2],
            "course": p.course,
            "speed_kt": p.speed_kt,
            "altitude_ft": p.altitude_ft,
            "ambiguity": p.ambiguity,
            "phg": p.phg[:4],
            "comment": p.comment[:200],
            "freq": p.freq[:10],
            "tone": p.tone[:5],
            "offset_khz": p.offset_khz,
            "freq_at": now if p.freq else None,
            "mice_status": p.mice_status[:12],
            "device": p.device[:40],
            "via_rf": p.via_rf,
            "igate": p.igate[:9],
            "heard": now,
            "moved": state.moved_at,
        }
        self.deletes.discard(name)
        if mode == "full" and state.history_due(
            now, lat, lon, state.wrote_at, state.wrote_lat, state.wrote_lon
        ):
            state.wrote_at, state.wrote_lat, state.wrote_lon = now, lat, lon
            self.history.append((name[:9], now, lon, lat, p.course, p.speed_kt, p.altitude_ft))

    def _text(self, p, now):
        """Keep a message or bulletin for the sites that asked (FR-175 to FR-177)."""
        if p.kind == "message" and _ACK.match(p.text) and not p.msgno:
            return  # an acknowledgement or rejection, not a message
        sites = []
        for rule in self.rules:
            if p.kind == "message":
                wanted = (
                    rule.watch.matches(p.addressee)
                    or rule.msg_to.matches(p.addressee)
                    or rule.msg_from.matches(p.source)
                )
            elif not rule.bulletins or p.addressee.startswith(("NWS-", "NWS_")):
                wanted = False  # NWS products come to the app from NWS directly
            else:
                state = self.cache.get(p.source)
                wanted = rule.watch.matches(p.source) or (
                    state is not None and rule.contains(Point(state.lon, state.lat, srid=4326))
                )
            if wanted:
                sites.append(rule.id)
        if not sites:
            return
        raw = "\0".join((p.source, p.addressee, p.msgno, p.text))
        key = hashlib.blake2b(raw.encode("utf-8", "replace"), digest_size=16).hexdigest()
        held = self.messages.get(key)
        if held:
            held["heard_count"] += 1
            held["last_heard"] = now
            held["via_rf"] = held["via_rf"] or p.via_rf
            held["site_ids"] = sorted(set(held["site_ids"]) | set(sites))
            return
        self.messages[key] = {
            "key": key, "kind": p.kind, "source": p.source[:9], "addressee": p.addressee[:9],
            "text": p.text[:200], "msgno": p.msgno[:5], "via_rf": p.via_rf,
            "igate": p.igate[:9], "first_heard": now, "last_heard": now, "heard_count": 1,
            "site_ids": sites,
        }  # fmt: skip

    def take(self, now):
        """Hand over what's buffered since the last call (runs on the event loop: fast)."""
        seconds = (now - self.window_start).total_seconds() if self.window_start else 0
        batch = Batch(
            stations=self.stations,
            history=self.history,
            counts=self.counts,
            deletes=self.deletes,
            statuses=self.statuses,
            messages=self.messages,
            weather=self.weather,
            wx_obs=self.wx_obs,
            telemetry=self.telemetry,
            recent=list(self.recent),
            packets=self.packets,
            seconds=seconds,
            last_packet_at=self.last_packet_at,
        )
        self._reset()
        self.window_start = now
        cutoff = now - timedelta(seconds=DUPLICATE_SECONDS)
        self.dupes = {k: t for k, t in self.dupes.items() if t >= cutoff}
        return batch

    def forget_before(self, cutoff):
        self.cache = {k: s for k, s in self.cache.items() if s.heard >= cutoff}
        self.tdefs = {k: v for k, v in self.tdefs.items() if k in self.cache}
        self.tvals = {k: v for k, v in self.tvals.items() if k in self.cache}
        self.gated = {
            g: {s: t for s, t in seen.items() if t >= cutoff}
            for g, seen in self.gated.items()
            if any(t >= cutoff for t in seen.values())
        }

    def signals(self, now):
        """({site id: [signal]}, [station updates]) for the power and coverage signs."""
        by_site = {
            r.id: power.evaluate(self.cache, self.gated, r, r.power, now, self.last_seen)
            for r in self.rules
        }
        updates = []
        for call, st in self.cache.items():
            learned = st.learned
            interval = learned.interval()
            if interval or learned.voltage is not None:
                normal = learned.normal(now)
                updates.append((round(interval) if interval else None, learned.voltage,
                                round(normal, 2) if normal else None, call[:9]))  # fmt: skip
        return by_site, updates

    def _sites_of(self, callsign):
        state = self.cache.get(callsign)
        if state is None:
            return []
        point = Point(state.lon, state.lat, srid=4326)
        return [r for r in self.rules if r.contains(point)]

    def _weather(self, name, p, lat, lon, sites, now):
        """Keep a weather report (FR-178): the latest per station, and history if asked."""
        mode = max((r.weather_mode() for r in sites), key=RANK.get, default="off")
        if mode == "off":
            return
        wx = {k: p.wx.get(k) for k in WX_FIELDS}
        self.weather[name] = {"callsign": name[:9], "lon": lon, "lat": lat, "heard_at": now,
                              "via_rf": p.via_rf, **wx}  # fmt: skip
        state = self.cache.get(name)
        if (
            mode == "full"
            and state is not None
            and (state.wx_at is None or now - state.wx_at >= HISTORY_EVERY)
        ):
            state.wx_at = now
            self.wx_obs.append({"callsign": name[:9], "heard_at": now,
                                **{k: wx[k] for k in WX_OBS_FIELDS}})  # fmt: skip

    def _telemetry(self, p, now):
        """Telemetry values and definitions (FR-178). Always held in memory (the power signs
        use them); written when a site that covers the station keeps telemetry."""
        if p.telemetry_def:
            target = p.telemetry_def["target"][:9]
            merged = self.tdefs.setdefault(target, {})
            merged.update({k: v for k, v in p.telemetry_def.items() if k != "target"})
        else:
            target = p.source[:9]
            self.tvals[target] = {**p.telemetry, "heard_at": now}
        if not any(r.telemetry and not r.measure_only for r in self._sites_of(target)):
            return
        held = self.tvals.get(target) or {}
        self.telemetry[target] = {
            "callsign": target, "heard_at": held.get("heard_at") or now,
            "seq": str(held.get("seq", ""))[:5], "values": json.dumps(held.get("values") or []),
            "bits": held.get("bits", "")[:8], "defs": json.dumps(self.tdefs.get(target, {})),
        }  # fmt: skip


# ----------------------------------------------------------------------------- writes

_ACK = re.compile(r"^(ack|rej)[A-Za-z0-9}]{1,10}$")

_MESSAGE = """
INSERT INTO aprsmon_message (key, kind, source, addressee, text, msgno, via_rf, igate,
    first_heard, last_heard, heard_count, site_ids)
VALUES (%(key)s, %(kind)s, %(source)s, %(addressee)s, %(text)s, %(msgno)s, %(via_rf)s,
    %(igate)s, %(first_heard)s, %(last_heard)s, %(heard_count)s, %(site_ids)s)
ON CONFLICT (key) DO UPDATE SET
    last_heard = EXCLUDED.last_heard,
    heard_count = aprsmon_message.heard_count + EXCLUDED.heard_count,
    via_rf = aprsmon_message.via_rf OR EXCLUDED.via_rf,
    site_ids = ARRAY(SELECT DISTINCT unnest(aprsmon_message.site_ids || EXCLUDED.site_ids))
"""

WX_FIELDS = ("wind_dir", "wind_mph", "gust_mph", "temp_f", "rain_1h", "rain_24h",
             "rain_midnight", "humidity", "pressure_mb")  # fmt: skip
WX_OBS_FIELDS = ("wind_dir", "wind_mph", "gust_mph", "temp_f", "rain_1h", "humidity",
                 "pressure_mb")  # fmt: skip
_WEATHER = """
INSERT INTO aprsmon_weather (callsign, location, heard_at, via_rf, wind_dir, wind_mph,
    gust_mph, temp_f, rain_1h, rain_24h, rain_midnight, humidity, pressure_mb)
VALUES (%(callsign)s, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), %(heard_at)s,
    %(via_rf)s, %(wind_dir)s, %(wind_mph)s, %(gust_mph)s, %(temp_f)s, %(rain_1h)s,
    %(rain_24h)s, %(rain_midnight)s, %(humidity)s, %(pressure_mb)s)
ON CONFLICT (callsign) DO UPDATE SET location = EXCLUDED.location,
    heard_at = EXCLUDED.heard_at, via_rf = EXCLUDED.via_rf, wind_dir = EXCLUDED.wind_dir,
    wind_mph = EXCLUDED.wind_mph, gust_mph = EXCLUDED.gust_mph, temp_f = EXCLUDED.temp_f,
    rain_1h = EXCLUDED.rain_1h, rain_24h = EXCLUDED.rain_24h,
    rain_midnight = EXCLUDED.rain_midnight, humidity = EXCLUDED.humidity,
    pressure_mb = EXCLUDED.pressure_mb
"""
_WX_OBS = """
INSERT INTO aprsmon_weather_obs (callsign, heard_at, wind_dir, wind_mph, gust_mph, temp_f,
    rain_1h, humidity, pressure_mb)
VALUES (%(callsign)s, %(heard_at)s, %(wind_dir)s, %(wind_mph)s, %(gust_mph)s, %(temp_f)s,
    %(rain_1h)s, %(humidity)s, %(pressure_mb)s)
ON CONFLICT DO NOTHING
"""
_TELEMETRY = """
INSERT INTO aprsmon_telemetry (callsign, heard_at, seq, values, bits, defs)
VALUES (%(callsign)s, %(heard_at)s, %(seq)s, %(values)s::jsonb, %(bits)s, %(defs)s::jsonb)
ON CONFLICT (callsign) DO UPDATE SET heard_at = EXCLUDED.heard_at, seq = EXCLUDED.seq,
    values = EXCLUDED.values, bits = EXCLUDED.bits, defs = EXCLUDED.defs
"""

_UPSERT = """
INSERT INTO aprsmon_station (
    callsign, owner, location, kind, packet_kind, symbol, course, speed_kt, altitude_ft,
    ambiguity, phg, comment, status_text, freq, tone, offset_khz, freq_at, mice_status, device,
    via_rf, igate, first_heard, last_heard, last_moved
) VALUES (
    %(callsign)s, %(owner)s, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), %(kind)s,
    %(packet_kind)s, %(symbol)s, %(course)s, %(speed_kt)s, %(altitude_ft)s, %(ambiguity)s,
    %(phg)s, %(comment)s, '', %(freq)s, %(tone)s, %(offset_khz)s, %(freq_at)s, %(mice_status)s,
    %(device)s, %(via_rf)s, %(igate)s, %(heard)s, %(heard)s, %(moved)s
)
ON CONFLICT (callsign) DO UPDATE SET
    owner = EXCLUDED.owner, location = EXCLUDED.location, kind = EXCLUDED.kind,
    packet_kind = EXCLUDED.packet_kind, symbol = EXCLUDED.symbol, course = EXCLUDED.course,
    speed_kt = EXCLUDED.speed_kt,
    altitude_ft = COALESCE(EXCLUDED.altitude_ft, aprsmon_station.altitude_ft),
    ambiguity = EXCLUDED.ambiguity,
    phg = CASE WHEN EXCLUDED.phg <> '' THEN EXCLUDED.phg ELSE aprsmon_station.phg END,
    comment = EXCLUDED.comment,
    freq = CASE WHEN EXCLUDED.freq <> '' THEN EXCLUDED.freq ELSE aprsmon_station.freq END,
    tone = CASE WHEN EXCLUDED.freq <> '' THEN EXCLUDED.tone ELSE aprsmon_station.tone END,
    offset_khz = CASE WHEN EXCLUDED.freq <> '' THEN EXCLUDED.offset_khz
                      ELSE aprsmon_station.offset_khz END,
    freq_at = COALESCE(EXCLUDED.freq_at, aprsmon_station.freq_at),
    mice_status = EXCLUDED.mice_status,
    device = CASE WHEN EXCLUDED.device <> '' THEN EXCLUDED.device
                  ELSE aprsmon_station.device END,
    via_rf = EXCLUDED.via_rf, igate = EXCLUDED.igate, last_heard = EXCLUDED.last_heard,
    last_moved = COALESCE(EXCLUDED.last_moved, aprsmon_station.last_moved)
"""
_HISTORY = """
INSERT INTO aprsmon_position (callsign, heard_at, location, course, speed_kt, altitude_ft)
VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s, %s, %s)
ON CONFLICT DO NOTHING
"""
_COUNTS = """
INSERT INTO aprsmon_hour_count
    (hour, site_id, packet_kind, station_kind, via_rf, packets, history_rows, first_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT ON CONSTRAINT aprsmon_hour_count_uniq DO UPDATE SET
    packets = aprsmon_hour_count.packets + EXCLUDED.packets,
    history_rows = aprsmon_hour_count.history_rows + EXCLUDED.history_rows
"""


def _insert_history(cur, rows, now):
    try:
        with transaction.atomic():
            cur.executemany(_HISTORY, rows)
    except Exception:  # no partition for an hour in the batch (e.g. just after start or
        # an hour boundary): create them from the oldest row's hour, then retry
        oldest = min(row[1] for row in rows)
        hours = int((now - oldest).total_seconds() // 3600) + 3
        partitions.ensure(oldest, hours_ahead=hours)
        with transaction.atomic():
            cur.executemany(_HISTORY, rows)


def write(batch, now):
    """Write one batch in a single transaction (runs on a worker thread)."""
    site_ids = set(Site.objects.values_list("pk", flat=True))
    with transaction.atomic(), connection.cursor() as cur:
        if batch.deletes:
            Station.objects.filter(callsign__in=list(batch.deletes)).delete()
        if batch.stations:
            cur.executemany(_UPSERT, list(batch.stations.values()))
        if batch.history:
            _insert_history(cur, batch.history, now)
        for name, text in batch.statuses.items():
            cur.execute(
                "UPDATE aprsmon_station SET status_text = %s WHERE callsign = %s",
                [text[:200], name[:9]],
            )
        rows = [
            (hour, site, pkind, skind, rf, n, hist, first)
            for (hour, site, pkind, skind, rf), (n, hist, first) in batch.counts.items()
            if site is None or site in site_ids  # a site removed meanwhile
        ]
        if rows:
            cur.executemany(_COUNTS, rows)
        if batch.messages:
            cur.executemany(_MESSAGE, list(batch.messages.values()))
        if batch.weather:
            cur.executemany(_WEATHER, list(batch.weather.values()))
        if batch.wx_obs:
            cur.executemany(_WX_OBS, batch.wx_obs)
        if batch.telemetry:
            cur.executemany(_TELEMETRY, list(batch.telemetry.values()))
        Recent.objects.update_or_create(
            id=1, defaults={"lines": batch.recent, "updated_at": now}
        )  # fmt: skip
        rate = round(batch.packets / batch.seconds, 2) if batch.seconds else 0
        update = {"packets_per_second": rate, "updated_at": now}
        if batch.last_packet_at:
            update["last_packet_at"] = batch.last_packet_at
        Monitor.objects.filter(id=1).update(**update)


def housekeeping(rules, now):
    """Partitions, retention and the size cap. Returns whether the cap is in force."""
    monitor = Monitor.get()
    partitions.ensure(now)
    retention = timedelta(hours=effective_retention(rules))
    partitions.drop_before(now - retention)
    Station.objects.filter(last_heard__lt=now - retention).delete()
    Message.objects.filter(last_heard__lt=now - retention).delete()
    Weather.objects.filter(heard_at__lt=now - retention).delete()
    WeatherObs.objects.filter(heard_at__lt=now - retention).delete()
    Telemetry.objects.filter(heard_at__lt=now - retention).delete()
    keep_counts = timedelta(hours=limits.max_retention_hours())
    HourCount.objects.filter(hour__lt=_hour(now) - keep_counts).delete()

    with connection.cursor() as cur:
        cur.execute("SELECT pg_database_size(current_database())")
        size = cur.fetchone()[0]
    capped_at = monitor.capped_at
    if capped_at and now - capped_at >= CAP_HOLD:
        capped_at = None
    if size > limits.size_cap_bytes() and capped_at is None:
        logger.warning("APRS database over its size cap: keeping last positions only")
        capped_at = now
        partitions.drop_all()
        partitions.ensure(now)
        with connection.cursor() as cur:
            cur.execute("SELECT pg_database_size(current_database())")
            size = cur.fetchone()[0]
    Monitor.objects.filter(id=1).update(db_bytes=size, capped_at=capped_at, updated_at=now)
    return capped_at is not None


def _set_monitor(**fields):
    try:
        Monitor.get()
        Monitor.objects.filter(id=1).update(updated_at=datetime.now(UTC), **fields)
    except Exception:
        logger.warning("Could not write the APRS monitor state", exc_info=True)


# ------------------------------------------------------------------------- the loop


async def _session(proc, rules_filter):
    host, _, port = limits.server().rpartition(":")
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, int(port or 14580)), timeout=30
    )
    current = rules_filter
    login = f"user {limits.login_callsign()} pass -1 vers {VERSION} filter {current}\r\n"
    writer.write(login.encode("ascii", "replace"))
    await writer.drain()
    await _db(
        _set_monitor, connected=True, server=limits.server(), filter=current, detail="Connected"
    )
    logger.info("APRS-IS connected to %s, filter %s", limits.server(), current)

    async def flusher():
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            batch = proc.take(datetime.now(UTC))
            try:
                await _db(write, batch, datetime.now(UTC))
            except Exception as exc:  # a bad batch is dropped; the connection stays up
                logger.warning("Could not write an APRS batch: %s", exc, exc_info=True)
                proc.recent.clear()  # in case the bad line is there; it refills in seconds
                await _db(_set_monitor, detail=f"Last write failed: {str(exc)[:150]}")

    async def refresher():
        nonlocal current
        while True:
            await asyncio.sleep(SITES_SECONDS)
            proc.rules = await _db(load_sites)
            wanted = build_filter(proc.rules)
            if not wanted:
                raise ConnectionAbortedError("no site has an area any more")
            if wanted != current:
                current = wanted
                # A server command (changes what we're sent); still nothing transmitted.
                writer.write(f"#filter {current}\r\n".encode("ascii", "replace"))
                await writer.drain()
                await _db(_set_monitor, filter=current)

    async def keeper():
        while True:
            await asyncio.sleep(HOUSEKEEPING_SECONDS)
            proc.capped = await _db(housekeeping, proc.rules, datetime.now(UTC))
            proc.forget_before(datetime.now(UTC) - timedelta(hours=effective_retention(proc.rules)))
            try:  # possible power and coverage signs (FR-179)
                by_site, updates = proc.signals(datetime.now(UTC))
                await _db(power.write, by_site, updates)
            except Exception:
                logger.warning("Could not work out the APRS power signs", exc_info=True)

    server_note = ""

    async def reader_loop():
        nonlocal server_note
        while True:
            raw = await asyncio.wait_for(reader.readline(), timeout=SILENCE_SECONDS)
            if not raw:
                # The server's last own line often says why (port full, a bad filter…).
                note = f" (server said: {server_note[:100]})" if server_note else ""
                raise ConnectionResetError("server closed the connection" + note)
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("#") and not _keepalive(line):
                server_note = line[1:].strip()
            proc.feed(line, datetime.now(UTC))

    tasks = [asyncio.create_task(t()) for t in (flusher, refresher, keeper, reader_loop)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        writer.close()
        try:
            batch = proc.take(datetime.now(UTC))
            await _db(write, batch, datetime.now(UTC))
        except Exception:
            logger.warning("Could not write the last APRS batch", exc_info=True)


def _keepalive(line):
    """The server's 20-second "# aprsc 2.1.19 17 Dec 2026 00:51:49 GMT T2USANE 1.2.3.4:14580"
    (or javAPRSSrvr's equivalent): nothing to keep."""
    return bool(re.match(r"^#\s*(aprsc|javAPRSSrvr)\b", line))


async def _run():
    proc = Processor()
    backoff = 5
    await _db(_set_monitor, started_at=datetime.now(UTC), connected=False, detail="Starting")
    while True:
        try:
            proc.rules = await _db(load_sites)
            proc.capped = await _db(housekeeping, proc.rules, datetime.now(UTC))
            wanted = build_filter(proc.rules)
            if not limits.login_callsign():
                await _db(
                    _set_monitor, connected=False, filter="",
                    detail="Waiting: set APRS_IS_CALLSIGN to your callsign in the monitor's env "
                    "(APRS-IS refuses N0CALL), then restart aprs-listen",
                )  # fmt: skip
                await asyncio.sleep(300)
                continue
            if not wanted:
                await _db(
                    _set_monitor, connected=False, filter="",
                    detail="Waiting: no site has sent its area yet",
                )  # fmt: skip
                await asyncio.sleep(await _db(idle_seconds))
                continue
            started = datetime.now(UTC)
            await _session(proc, wanted)
            backoff = 5
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            lasted = (datetime.now(UTC) - started).total_seconds() if "started" in locals() else 0
            if lasted >= STABLE_SECONDS:
                backoff = 5  # it had been fine: an ordinary drop, reconnect soon
            logger.warning("APRS-IS session ended after %d s: %s; retrying in %d s",
                           lasted, exc, backoff)  # fmt: skip
            await _db(_set_monitor, connected=False, detail=f"Reconnecting: {str(exc)[:150]}")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300)


async def _db(fn, *args, **kwargs):
    """Run a database call on a worker thread, with a fresh connection if the old one died."""

    def call():
        close_old_connections()
        return fn(*args, **kwargs)

    return await asyncio.to_thread(call)


def run():
    asyncio.run(_run())
