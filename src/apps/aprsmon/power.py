"""Possible power-outage and coverage signs (FR-179), from what the listener learns.

**Learned per station** (in the listener's memory, and written to its Station row): the usual
time between its packets (median of the last 15 gaps) and its supply voltage now and
normally (median over the last day, by 4-hour time of day for a solar site, one whose
voltage swings more than 1 V in a day). Voltage comes from telemetry (the channel named or
measured in volts, scaled by the station's EQNS) or from a comment or status ("13.8V",
"Vbat=12.6").

**Signals** for each site's area, every few minutes, all shown as *possible*:

- **low_voltage**: at least the site's drop (default 1 V) below its normal;
- **on_battery**: a telemetry bit named AC / MAINS / PWR / GRID / POWER showing off, or a
  comment or status with a keyword ("ON BATTERY", "AC FAIL", …; the site's list);
- **silent**: a fixed station, digipeater, iGate or weather station (or one the site always
  watches) not heard for max(30 min, the multiple (default 3) × its usual interval), heard
  in the last day;
- **outage**: at least the site's cluster size (default 3) of silent stations within 15 km of
  each other, being at least 40% of the usual stations around them;
- **igate_silent**: a silent iGate that passed on RF stations in the last day (they lose
  coverage there);
- **feed_problem**: under half the usual stations heard area-wide in 30 min, or nothing at
  all for 5 minutes: our feed, not an outage, so no silent or outage signs then.
"""

import re
import statistics
from collections import deque
from datetime import timedelta

from django.contrib.gis.geos import MultiPoint, Point
from django.db import connection, transaction

SIGNALS = ("low_voltage", "on_battery", "silent", "outage", "igate_silent")
DEFAULTS = {
    "signals": list(SIGNALS),
    "voltage_drop": 1.0,
    "min_cluster": 3,
    "silence_multiple": 3,
    "keywords": [
        "ON BATTERY",
        "ON BATT",
        "AC FAIL",
        "AC POWER FAIL",
        "ON GEN",
        "POWER OUT",
        "MAINS FAIL",
    ],  # fmt: skip
    "always_watch": [],
}
WATCHED_KINDS = {"fixed", "digipeater", "igate", "weather"}
POWER_BITS = ("AC", "MAINS", "PWR", "GRID", "POWER")
CLUSTER_M = 15000
SILENT_MIN = timedelta(minutes=30)
LOOKBACK = timedelta(hours=24)
RECENT = timedelta(minutes=30)
FEED_DEAD = timedelta(minutes=5)
MAX_INTERVAL = 2 * 3600  # stations that beacon less often than this aren't judged silent
VOLT_EVERY = timedelta(minutes=10)
VOLT_FRESH = timedelta(hours=2)
VOLTS = re.compile(r"(?:\bV(?:BAT|BATT|IN|CC)?\s*[=:]\s*(\d{1,2}(?:\.\d{1,2})?)\b|"
                   r"\b(\d{1,2}\.\d{1,2})\s?V(?:olts?|DC)?\b)", re.I)  # fmt: skip


def settings(config):
    """A site's power settings, cleaned (config["power"] as the app sent it)."""
    raw = config.get("power") if isinstance(config.get("power"), dict) else {}
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    if isinstance(raw.get("signals"), list):
        out["signals"] = [s for s in raw["signals"] if s in SIGNALS]
    for key, lo, hi, cast in (("voltage_drop", 0.2, 5.0, float), ("min_cluster", 2, 20, int),
                              ("silence_multiple", 2, 10, float)):  # fmt: skip
        try:
            out[key] = max(lo, min(cast(raw.get(key, out[key])), hi))
        except (TypeError, ValueError):
            pass
    if isinstance(raw.get("keywords"), list):
        out["keywords"] = [str(k).upper().strip()[:30] for k in raw["keywords"] if str(k).strip()]
    if isinstance(raw.get("always_watch"), list):
        out["always_watch"] = [str(c).upper().strip()[:9] for c in raw["always_watch"]][:200]
    return out


class Learned:
    """What's learned about one station (kept on the listener's per-station state)."""

    def __init__(self):
        self.last_packet = None
        self.gaps = deque(maxlen=15)
        self.volts = deque(maxlen=200)  # (when, volts), at most one each 10 minutes
        self.voltage = None
        self.voltage_at = None
        self.on_battery = ""  # what said so, or ""
        self.low_since = None
        self.batt_since = None

    def interval(self):
        return statistics.median(self.gaps) if len(self.gaps) >= 3 else None

    def normal(self, now):
        recent = [(t, v) for t, v in self.volts if now - t <= LOOKBACK]
        if len(recent) < 6:
            return None
        values = [v for _, v in recent]
        if max(values) - min(values) > 1.0:  # solar: compare with the same time of day
            bucket = now.hour // 4
            same = [v for t, v in recent if t.hour // 4 == bucket and now - t > VOLT_EVERY]
            return statistics.median(same) if len(same) >= 3 else None
        return statistics.median(values)


def _voltage(p, defs, values):
    """Supply voltage from telemetry (with the station's definitions) or text, or None."""
    if values:
        defs = defs or {}
        parm, unit = defs.get("parm") or [], defs.get("unit") or []
        eqns = defs.get("eqns") or [[0, 1, 0]] * 5
        for i, raw in enumerate(values[:5]):
            if raw is None:
                continue
            name = (parm[i] if i < len(parm) else "").lower()
            measure = (unit[i] if i < len(unit) else "").strip().lower()
            if measure in ("v", "volt", "volts", "vdc") or re.search(
                r"volt|batt|vbat|vin|bus", name
            ):
                a, b, c = eqns[i] if i < len(eqns) else (0, 1, 0)
                volts = a * raw * raw + b * raw + c
                if 5 <= volts <= 30:
                    return round(volts, 2)
    for text in (p.comment, p.text if p.kind == "status" else ""):
        m = VOLTS.search(text or "")
        if m:
            volts = float(m.group(1) or m.group(2))
            if 5 <= volts <= 30:
                return volts
    return None


def _battery_bits(defs, bits):
    """Which named power bit shows off (e.g. "AC"), or ""."""
    if not bits or not defs:
        return ""
    parm = defs.get("parm") or []
    sense = defs.get("bits") or "11111111"
    for i, bit in enumerate(bits):
        name = (parm[5 + i] if 5 + i < len(parm) else "").strip().upper()
        if name and any(re.search(rf"\b{w}\b", name) for w in POWER_BITS):
            on = bit == (sense[i] if i < len(sense) else "1")
            if not on:
                return f"{name} off"
    return ""


def observe(learned, p, now, defs, tele, keywords):
    """One packet from this station: interval, voltage and on-battery signs."""
    if learned.last_packet is not None:
        gap = (now - learned.last_packet).total_seconds()
        if gap >= 30:
            learned.gaps.append(gap)
    learned.last_packet = now
    values = tele.get("values") if tele and p.telemetry else None
    volts = _voltage(p, defs, values)
    if volts is not None:
        learned.voltage, learned.voltage_at = volts, now
        if not learned.volts or now - learned.volts[-1][0] >= VOLT_EVERY:
            learned.volts.append((now, volts))
    said = ""
    if p.telemetry:
        said = _battery_bits(defs, p.telemetry.get("bits"))
    text = " ".join(x for x in (p.comment, p.text if p.kind == "status" else "") if x).upper()
    if not said and text:
        said = next((k for k in keywords if k and k in text), "")
    if p.telemetry or text:  # only a packet that could say so changes it
        learned.on_battery = said
        learned.batt_since = (learned.batt_since or now) if said else None


def _close(a, b):
    from .listen import _metres

    return _metres(a.lat, a.lon, b.lat, b.lon) <= CLUSTER_M


def evaluate(cache, gated, rule, cfg, now, last_packet_at):
    """The signals for one site: a list of dicts for aprsmon_signal (without the site)."""
    out = []
    watch = set(cfg["always_watch"])
    usual = []
    for call, st in cache.items():
        learned = getattr(st, "learned", None)
        if learned is None or learned.last_packet is None:
            continue
        if not rule.contains(Point(st.lon, st.lat, srid=4326)):
            continue
        fresh = learned.voltage_at is not None and now - learned.voltage_at <= VOLT_FRESH
        normal = learned.normal(now)
        if (
            "low_voltage" in cfg["signals"] and fresh and normal
            and learned.voltage <= normal - cfg["voltage_drop"]
        ):  # fmt: skip
            learned.low_since = learned.low_since or now
            trend = [[t.isoformat(), v] for t, v in list(learned.volts)[-12:]]
            out.append(_sig("low_voltage", call, st, learned.low_since, voltage=learned.voltage,
                            normal=round(normal, 2), trend=trend))  # fmt: skip
        else:
            learned.low_since = None
        if (
            "on_battery" in cfg["signals"]
            and learned.on_battery
            and (now - learned.last_packet <= VOLT_FRESH)
        ):
            out.append(_sig("on_battery", call, st, learned.batt_since, said=learned.on_battery))
        interval = learned.interval()
        kind = getattr(st, "kind", "")
        if (
            (kind in WATCHED_KINDS or call in watch)
            and interval and interval <= MAX_INTERVAL
            and now - learned.last_packet <= LOOKBACK
        ):  # fmt: skip
            usual.append((call, st, learned, interval))

    heard = [u for u in usual if now - u[2].last_packet <= RECENT]
    if (
        last_packet_at is None
        or now - last_packet_at > FEED_DEAD
        or (len(usual) >= 10 and len(heard) < 0.5 * len(usual))
    ):
        out.append({"kind": "feed_problem", "callsign": "", "location": None, "area": None,
                    "since": last_packet_at, "detail": {"usual": len(usual),
                                                        "heard": len(heard)}})  # fmt: skip
        return out

    def is_silent(u):
        _, _, learned, interval = u
        quiet = now - learned.last_packet
        return quiet > max(SILENT_MIN, timedelta(seconds=cfg["silence_multiple"] * interval))

    silent = [u for u in usual if is_silent(u)]
    for call, st, learned, interval in silent:
        if "silent" in cfg["signals"]:
            out.append(_sig("silent", call, st, learned.last_packet,
                            usual_interval_s=round(interval), station_kind=st.kind))  # fmt: skip
        if "igate_silent" in cfg["signals"] and getattr(st, "kind", "") == "igate":
            passed = [s for s, t in (gated.get(call) or {}).items() if now - t <= LOOKBACK]
            if passed:
                out.append(_sig("igate_silent", call, st, learned.last_packet,
                                rf_stations=len(passed), examples=sorted(passed)[:10]))  # fmt: skip

    if "outage" in cfg["signals"] and len(silent) >= cfg["min_cluster"]:
        out.extend(_clusters(silent, usual, cfg, now))
    return out


def _clusters(silent, usual, cfg, now):
    """Groups of silent stations within 15 km of each other (single link)."""
    parent = list(range(len(silent)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(silent)):
        for j in range(i + 1, len(silent)):
            if _close(silent[i][1], silent[j][1]):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(silent)):
        groups.setdefault(find(i), []).append(silent[i])
    out = []
    for members in groups.values():
        if len(members) < cfg["min_cluster"]:
            continue
        around = [u for u in usual if any(_close(u[1], m[1]) for m in members)]
        if len(members) < 0.4 * len(around):
            continue
        points = MultiPoint([Point(m[1].lon, m[1].lat) for m in members], srid=4326)
        hull = points.convex_hull
        area = hull.buffer(0.02) if hull.geom_type != "Polygon" else hull.buffer(0.01)
        heard = len(around) - len(members)
        out.append({
            "kind": "outage", "callsign": "",
            "location": points.centroid, "area": area,
            "since": min(m[2].last_packet for m in members),
            "detail": {"silent": sorted(m[0] for m in members), "usual": len(around),
                       "heard": heard,
                       "heard_pct": round(100 * heard / len(around)) if around else 0},
        })  # fmt: skip
    return out


def _sig(kind, call, st, since, **detail):
    return {"kind": kind, "callsign": call[:9], "location": Point(st.lon, st.lat, srid=4326),
            "area": None, "since": since, "detail": detail}  # fmt: skip


def write(by_site, updates):
    """Replace each site's signals; store learned intervals and voltages on station rows."""
    from .models import Signal

    with transaction.atomic():
        for site_id, signals in by_site.items():
            Signal.objects.filter(site_id=site_id).delete()
            Signal.objects.bulk_create(
                [Signal(site_id=site_id, **s) for s in signals], batch_size=500
            )
        if updates:
            with connection.cursor() as cur:
                cur.executemany(
                    "UPDATE aprsmon_station SET beacon_interval_s = %s, voltage = %s,"
                    " voltage_normal = %s WHERE callsign = %s",
                    updates,
                )
