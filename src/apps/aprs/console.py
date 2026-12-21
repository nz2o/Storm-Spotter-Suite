"""Config → APRS (FR-169 to FR-173): the monitor's state, what to collect, what's in the feed,
recent raw packets, and how the map shows stations."""

from datetime import datetime

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.aprsmon.classify import LABELS, PACKET_LABELS, STATION_KINDS

from . import client, config, live, sync

ROW_BYTES = 330  # one history row with its index share, measured on PostGIS 17
COUNTED_ONLY = set()  # everything is kept now (FR-178): nothing is counted only


def census():
    """The monitor's last 24 hours for our area, as the page's two tables. None if unreachable."""
    try:
        data = client.get("/v1/census", {"hours": 24})
    except client.MonitorUnavailable:
        return None
    if not data:
        return None
    cfg = config.get()
    hours = max((data.get("seconds") or 0) / 3600, 1 / 60)
    kinds = {k: {"packets": 0, "rows": 0, "rf": 0} for k in STATION_KINDS}
    types = {}
    for r in data.get("rows", []):
        t = types.setdefault(r["packet_kind"], {"packets": 0, "positioned": 0})
        t["packets"] += r["packets"]
        if r["positioned"]:
            t["positioned"] += r["packets"]
            k = kinds.setdefault(r["station_kind"], {"packets": 0, "rows": 0, "rf": 0})
            k["packets"] += r["packets"]
            k["rows"] += r["history_rows"]
            k["rf"] += r["packets"] if r["via_rf"] else 0
    by_kind, all_mb, chosen_mb = [], 0.0, 0.0
    for key in STATION_KINDS:
        k = kinds[key]
        mb = k["rows"] / hours * 72 * ROW_BYTES / 1e6
        all_mb += mb
        if cfg["store"][key] == "full" and cfg["history"] == "full":
            chosen_mb += mb
        by_kind.append({
            "key": key,
            "label": LABELS[key],
            "per_hour": round(k["packets"] / hours),
            "rows_per_hour": round(k["rows"] / hours),
            "mb": round(mb, 1),
            "rf": round(100 * k["rf"] / k["packets"]) if k["packets"] else None,
            "store": cfg["store"][key],
        })  # fmt: skip
    by_type = sorted(
        (
            {
                "label": PACKET_LABELS.get(key, key),
                "per_hour": round(t["packets"] / hours),
                "positioned": round(100 * t["positioned"] / t["packets"]) if t["packets"] else 0,
                "note": "Counted only for now" if key in COUNTED_ONLY else "",
            }
            for key, t in types.items()
        ),
        key=lambda r: -r["per_hour"],
    )
    return {
        "since": _when(data.get("since")),
        "hours": round(hours, 1),
        "by_kind": by_kind,
        "by_type": by_type,
        "all_mb": round(all_mb, 1),
        "chosen_mb": round(chosen_mb, 1),
        "total_per_hour": sum(r["per_hour"] for r in by_type),
    }


def _when(text):
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


@staff_member_required
def page(request):
    cfg = config.get()
    state = sync.state()
    # The monitor's status now, not as it was at the last sync (the listener picks up new
    # settings within seconds, after the save's sync already read the status).
    mon = dict(state.get("status") or {})
    if client.configured():
        try:
            mon = dict(client.get("/v1/status") or mon)
        except client.MonitorUnavailable:
            pass
    for key in ("last_packet_at", "started_at", "capped_at", "updated_at"):
        mon[key] = _when(mon.get(key))
    wanted = sync.body(cfg)["version"] if client.configured() else ""
    return render(
        request,
        "console/aprs.html",
        {
            "cfg": cfg,
            "configured": client.configured(),
            "monitor_url": client.settings.APRS_MONITOR_URL,
            "state": state,
            "mon": mon,
            "synced_at": _when(state.get("synced_at")),
            "limits": state.get("limits") or (state.get("status") or {}).get("limits") or {},
            "in_sync": bool(wanted) and state.get("applied_version") == wanted,
            "census": census() if client.configured() else None,
            "history_choices": list(config.HISTORY.items()),
            "store_choices": list(config.STORE.items()),
            "who_choices": list(config.WHO_SHOWS.items()),
            "emergency_choices": list(config.EMERGENCY.items()),
            "audience_choices": list(config.AUDIENCES.items()),
            "weather_choices": list(config.WEATHER.items()),
            "power_choices": list(config.POWER_SIGNALS.items()),
            "repeater_kind_choices": list(config.REPEATER_KINDS.items()),
            "kinds": [(k, label, cfg["store"][k]) for k, label in config.KIND_LABELS],
            "followed": len(live.followers()),
        },
    )


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _watched(post):
    """Config → APRS → Watched callsigns from the form (cleaned by config.clean_watched)."""
    rows = []
    for i in [*range(_int(post.get("w_count"), 0)), "new"]:
        if post.get(f"w_del_{i}") or not post.get(f"w_call_{i}", "").strip():
            continue
        rows.append({
            "call": post.get(f"w_call_{i}", ""),
            "any_ssid": post.get(f"w_any_{i}") == "on",
            "audience": post.get(f"w_aud_{i}", ""),
            "slack_channel": post.get(f"w_ch_{i}", ""),
        })  # fmt: skip
    return rows


@staff_member_required
@require_POST
def save(request):
    post = request.POST
    values = {
        "enabled": post.get("enabled") == "on",
        "measure_only": post.get("measure_only") == "on",
        "margin_km": _int(post.get("margin_km"), config.DEFAULTS["margin_km"]),
        "history": post.get("history", ""),
        "retention_hours": _int(post.get("retention_hours"), config.DEFAULTS["retention_hours"]),
        "idle_seconds": _int(post.get("idle_seconds"), config.DEFAULTS["idle_seconds"]),
        "store": {k: post.get(f"store_{k}", "") for k in STATION_KINDS},
        "who_shows": post.get("who_shows", ""),
        "layer_default_on": post.get("layer_default_on") == "on",
        "emergency": post.get("emergency", ""),
        "live_rf_only": post.get("live_rf_only") == "on",
        "weather": post.get("weather", ""),
        "telemetry": post.get("telemetry") == "on",
        "weather_layer_default_on": post.get("weather_layer_default_on") == "on",
        "power": {
            "signals": post.getlist("power_signals"),
            "voltage_drop": post.get("power_voltage_drop"),
            "min_cluster": post.get("power_min_cluster"),
            "silence_multiple": post.get("power_silence_multiple"),
            "keywords": post.get("power_keywords", ""),
            "always_watch": post.get("power_always_watch", ""),
            "layer_default_on": post.get("power_layer_default_on") == "on",
            "slack_channel": post.get("power_slack_channel", ""),
        },
        "emergency_channel": post.get("emergency_channel", ""),
        "watched": _watched(post),
        "bulletins": {
            "on": post.get("bln_on") == "on",
            "show": post.get("bln_show") == "on",
            "keep": post.get("bln_keep", ""),
            "ignore": post.get("bln_ignore", ""),
            "slack_channel": post.get("bln_channel", ""),
        },
        "message_days": _int(post.get("message_days"), config.DEFAULTS["message_days"]),
        "repeater_use": post.get("repeater_use") == "on",
        "repeater_kinds": post.get("repeater_kinds", ""),
        "repeater_km": _int(post.get("repeater_km"), config.DEFAULTS["repeater_km"]),
    }
    config.save(values, by=request.user)
    result = sync.sync()
    if result.get("error") and client.configured():
        messages.error(request, f"Saved, but the monitor didn't take it: {result['error']}")
    else:
        messages.success(request, "APRS settings saved and sent to the monitor."
                         if client.configured() else "APRS settings saved.")  # fmt: skip
    return redirect(reverse("console:aprs"))


@staff_member_required
@require_POST
def sync_now(request):
    result = sync.sync()
    if result.get("error"):
        messages.error(request, result["error"])
    else:
        messages.success(request, "Sent to the monitor and read its status.")
    return redirect(reverse("console:aprs"))


@staff_member_required
def recent(request):
    """The last raw packets in our area (htmx partial); the monitor keeps 500 in memory."""
    try:
        data = client.get("/v1/recent") or {}
        error = ""
    except client.MonitorUnavailable as exc:
        data, error = {}, str(exc)
    lines = list(reversed(data.get("lines", [])))
    return render(request, "console/_aprs_recent.html", {"lines": lines, "error": error})
