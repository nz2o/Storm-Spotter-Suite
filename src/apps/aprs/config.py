"""APRS settings an administrator sets in Config → APRS (FR-169 to FR-173), stored in
core_site_setting "aprs.settings". What to collect goes to the monitor (apps.aprs.sync); how
it's shown (who shows, the layer's default, emergencies) stays here in the app."""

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
    # FR-173: posting to Slack comes with APRS messages (phase 3).
}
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
}
KIND_LABELS = [(k, LABELS[k]) for k in STATION_KINDS]


def _clamp(value, bounds, default):
    try:
        return max(bounds[0], min(int(value), bounds[1]))
    except (TypeError, ValueError):
        return default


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
    out["margin_km"] = _clamp(out["margin_km"], MARGIN_KM, DEFAULTS["margin_km"])
    out["idle_seconds"] = _clamp(out["idle_seconds"], IDLE_SECONDS, DEFAULTS["idle_seconds"])
    out["retention_hours"] = _clamp(
        out["retention_hours"], RETENTION_HOURS, DEFAULTS["retention_hours"]
    )
    for key, choices in (("history", HISTORY), ("who_shows", WHO_SHOWS),
                         ("emergency", EMERGENCY)):  # fmt: skip
        if out[key] not in choices:
            out[key] = DEFAULTS[key]
    return out


def save(values, by=None):
    current = get()
    current.update({k: v for k, v in values.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": current, "updated_by": by})
    return get()
