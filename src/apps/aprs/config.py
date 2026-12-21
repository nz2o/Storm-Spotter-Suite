"""APRS settings an administrator sets in Config → APRS (FR-169 to FR-173), stored in
core_site_setting "aprs.settings". What to collect goes to the monitor (apps.aprs.sync); how
it's shown (who shows, the layer's default, emergencies) stays here in the app."""

import re

from apps.aprsmon.classify import DEFAULT_STORE, LABELS, STATION_KINDS
from apps.core.models import SiteSetting

KEY = "aprs.settings"
HISTORY = {
    "full": "Full history (trails), up to the retention period",
    "latest": "Last position only (smallest)",
    "off": "Off: keep nothing, count only",
}
STORE = {
    "full": "Full history",
    "latest": "Last position only",
    "off": "Don't keep",
}
WHO_SHOWS = {
    "all": "Everyone heard",
    "no_infra": "Everyone except weather stations, digipeaters and gateways",
    "registered": "Registered users only (callsigns of approved accounts)",
    "net": "Net participants only (checked in to an open net)",
}
EMERGENCY = {
    "highlight": "Highlight on the map",
    "highlight_slack": "Highlight on the map and post to Slack",
}
# Who in the app sees a watched callsign's messages (FR-175).
AUDIENCES = {
    "admins": "Administrators",
    "net_managers": "Net managers and administrators",
    "net_control": "Net control, net managers and administrators",
    "registered": "All registered users",
}
MESSAGE_DAYS = (1, 365)
MAX_WATCHED = 50
BULLETIN_DEFAULTS = {"on": False, "show": True, "slack_channel": "", "keep": "", "ignore": ""}
# Repeaters' "last used" from APRS (FR-62): which stations' beaconed voice frequency counts.
REPEATER_KINDS = {
    "moving": "Mobile stations only (default: a home station parked on a repeater all day "
    "would make it look always in use)",
    "all": "Mobile, fixed and other stations",
}
REPEATER_KM = (5, 300)
MARGIN_KM = (0, 500)
RETENTION_HOURS = (1, 72)
IDLE_SECONDS = (5, 300)
DEFAULTS = {
    "enabled": False,
    "measure_only": True,  # the first run only counts, so the cost is known first
    "margin_km": 150,
    "history": "full",
    "retention_hours": 72,
    # How often the monitor, while it has no area from any site, looks for new settings.
    "idle_seconds": 10,
    "store": dict(DEFAULT_STORE),
    "who_shows": "no_infra",
    "layer_default_on": False,
    "emergency": "highlight",
    # APRS as live location (FR-174): use only positions heard on RF (not internet-only).
    "live_rf_only": False,
    # Messages and bulletins (FR-175 to FR-177).
    "watched": [],  # [{"call", "any_ssid", "audience", "slack_channel"}]
    "bulletins": dict(BULLETIN_DEFAULTS),
    "message_days": 30,
    "emergency_channel": "",  # Slack channel for Mic-E emergencies (FR-173)
    # Weather and telemetry (FR-178).
    "weather": "latest",
    "telemetry": False,
    "weather_layer_default_on": False,
    # Possible power-outage and coverage signs (FR-179).
    "power": {},
    # Repeaters' "last used" (FR-62): also from stations nearby beaconing its frequency.
    "repeater_use": True,
    "repeater_kinds": "moving",
    "repeater_km": 80,
}
POWER_SIGNALS = {
    "low_voltage": "Low voltage (below the station's learned normal)",
    "on_battery": "On battery (telemetry bits, or keywords in a comment or status)",
    "silent": "Single stations gone silent",
    "outage": "Clusters of stations gone silent (possible outage)",
    "igate_silent": "iGates gone silent (lost coverage)",
}
POWER_DEFAULTS = {
    "signals": list(POWER_SIGNALS),
    "voltage_drop": 1.0,
    "min_cluster": 3,
    "silence_multiple": 3,
    "keywords": "ON BATTERY, ON BATT, AC FAIL, AC POWER FAIL, ON GEN, POWER OUT, MAINS FAIL",
    "always_watch": "",
    "layer_default_on": False,
    "slack_channel": "",
}
WEATHER = {
    "latest": "Latest reading of each station (default)",
    "full": "With history (24-hour charts in the popups)",
    "off": "Off",
}
KIND_LABELS = [(k, LABELS[k]) for k in STATION_KINDS]


def _clamp(value, bounds, default):
    try:
        return max(bounds[0], min(int(value), bounds[1]))
    except (TypeError, ValueError):
        return default


def _channel(value):
    """A Slack channel: its ID (C0123ABCD, as Config → Slack uses) or #name; else ""."""
    value = str(value or "").strip()
    return value if re.fullmatch(r"#?[A-Za-z0-9_.-]{1,80}", value) else ""


def _groups(value):
    """Bulletin groups, e.g. "ARES, SKYWARN" → "ARES,SKYWARN" (letters and digits, 1–5)."""
    words = re.split(r"[\s,]+", str(value or "").upper())
    return ",".join(sorted({w for w in words if re.fullmatch(r"[A-Z0-9]{1,5}", w)}))


def clean_watched(rows):
    """Watched callsigns as saved: valid calls, known audiences, at most MAX_WATCHED."""
    from apps.aprsmon.follow import PATTERN

    out, seen = [], set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        call = str(row.get("call", "")).strip().upper().removesuffix("-*")
        if not PATTERN.match(call) or call in seen:
            continue
        seen.add(call)
        out.append({
            "call": call,
            "any_ssid": bool(row.get("any_ssid")) and "-" not in call,
            "audience": row.get("audience") if row.get("audience") in AUDIENCES else "admins",
            "slack_channel": _channel(row.get("slack_channel")),
        })  # fmt: skip
    return out[:MAX_WATCHED]


def _num(value, lo, hi, default, cast=float):
    try:
        return max(lo, min(cast(value), hi))
    except (TypeError, ValueError):
        return default


def clean_power(raw):
    raw = raw if isinstance(raw, dict) else {}
    d = POWER_DEFAULTS
    signals = raw.get("signals")
    keywords = raw.get("keywords", d["keywords"])
    calls = re.split(r"[\s,]+", str(raw.get("always_watch", "")).upper())
    return {
        "signals": [s for s in signals if s in POWER_SIGNALS]
        if isinstance(signals, list)
        else list(d["signals"]),
        "voltage_drop": _num(raw.get("voltage_drop"), 0.2, 5.0, d["voltage_drop"]),
        "min_cluster": _num(raw.get("min_cluster"), 2, 20, d["min_cluster"], int),
        "silence_multiple": _num(raw.get("silence_multiple"), 2, 10, d["silence_multiple"]),
        "keywords": ", ".join(
            k.strip().upper()[:30] for k in str(keywords).split(",") if k.strip()
        )[:600],
        "always_watch": " ".join(c for c in calls if re.fullmatch(r"[A-Z0-9]{3,6}(-\d{1,2})?", c)),
        "layer_default_on": bool(raw.get("layer_default_on")),
        "slack_channel": _channel(raw.get("slack_channel")),
    }


def watch_patterns(cfg):
    """The watched callsigns as follow patterns (CALL-* for any SSID)."""
    return sorted(f"{w['call']}-*" if w["any_ssid"] else w["call"] for w in cfg["watched"])


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    saved = row.value if row and isinstance(row.value, dict) else {}
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    out.update({k: v for k, v in saved.items() if k in DEFAULTS and k != "store"})
    store = saved.get("store") if isinstance(saved.get("store"), dict) else {}
    out["store"] = {k: store.get(k) if store.get(k) in STORE else DEFAULT_STORE[k]
                    for k in STATION_KINDS}  # fmt: skip
    out["enabled"] = bool(out["enabled"])
    out["measure_only"] = bool(out["measure_only"])
    out["layer_default_on"] = bool(out["layer_default_on"])
    out["live_rf_only"] = bool(out["live_rf_only"])
    out["watched"] = clean_watched(out["watched"])
    raw = saved.get("bulletins") if isinstance(saved.get("bulletins"), dict) else {}
    out["bulletins"] = {
        "on": bool(raw.get("on", False)),
        "show": bool(raw.get("show", True)),
        "slack_channel": _channel(raw.get("slack_channel")),
        "keep": _groups(raw.get("keep")),
        "ignore": _groups(raw.get("ignore")),
    }
    out["message_days"] = _clamp(out["message_days"], MESSAGE_DAYS, DEFAULTS["message_days"])
    out["emergency_channel"] = _channel(out["emergency_channel"])
    if out["weather"] not in WEATHER:
        out["weather"] = DEFAULTS["weather"]
    out["telemetry"] = bool(out["telemetry"])
    out["weather_layer_default_on"] = bool(out["weather_layer_default_on"])
    out["power"] = clean_power(saved.get("power"))
    out["margin_km"] = _clamp(out["margin_km"], MARGIN_KM, DEFAULTS["margin_km"])
    out["idle_seconds"] = _clamp(out["idle_seconds"], IDLE_SECONDS, DEFAULTS["idle_seconds"])
    out["retention_hours"] = _clamp(
        out["retention_hours"], RETENTION_HOURS, DEFAULTS["retention_hours"]
    )
    out["repeater_use"] = bool(out["repeater_use"])
    out["repeater_km"] = _clamp(out["repeater_km"], REPEATER_KM, DEFAULTS["repeater_km"])
    for key, choices in (("history", HISTORY), ("who_shows", WHO_SHOWS),
                         ("emergency", EMERGENCY), ("repeater_kinds", REPEATER_KINDS)):  # fmt: skip
        if out[key] not in choices:
            out[key] = DEFAULTS[key]
    return out


def save(values, by=None):
    current = get()
    current.update({k: v for k, v in values.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": current, "updated_by": by})
    return get()
