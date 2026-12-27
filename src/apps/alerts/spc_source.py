"""Where SPC outlooks and Mesoscale Discussions come from (owner requests 2026-12-23,
2026-12-26).

The Iowa Environmental Mesonet (IEM) republishes both and is preferred; SPC's own site is
the fallback (Config → Polling → SPC outlooks and MDs: preferred source and fallback). SPC's
CDN refuses servers that ask it too often, so SPC is asked as little as possible:
- Outlooks: SPC's files are checked every poll only around each scheduled issuance
  (SPC_WINDOW), otherwise once an hour per outlook, for the odd unscheduled update.
- MDs: NWWS-OI pushes each one as it's issued (product SWOMCD, stored by the nwws
  service). While NWWS-OI is connected, the MD poll runs only every MD_BACKSTOP_SECONDS,
  to catch one the push missed.

IEM's data is turned into what the SPC parser already reads:
- Outlooks: /api/1/nws/spc_outlook.geojson gives one issuance (a day, a valid date and an
  "issuance cycle") as features with a category (CATEGORICAL, TORNADO, ...) and threshold
  (SLGT, 0.05, CIG1, ...). They're rebuilt as SPC-style layers (DN, LABEL, LABEL2, SPC's
  colours, ISSUE_ISO / VALID_ISO / EXPIRE_ISO). IEM has no "latest" request and can take
  20 s or more to answer, so the issuance due now is worked out from SPC's fixed schedule
  (SCHEDULE) and IEM is asked only when a new one is due: nothing between issuances.
- MDs: /api/1/nws/spc_mcd.geojson lists the MDs valid now; /api/1/nwstext/<product id> gives
  each one's text, the same text SPC's MD page shows.
Links in posts and popups still point to SPC's pages (people's browsers aren't blocked).
"""

import html
import logging
from datetime import UTC, datetime, time, timedelta

import redis
from django.conf import settings

from apps.core.models import SiteSetting

logger = logging.getLogger(__name__)

SETTING_KEY = "alerts.spc_source"
SOURCES = {
    "spc": "SPC (spc.noaa.gov)",
    "iem": "Iowa Environmental Mesonet (republishes SPC)",
}
DEFAULTS = {"primary": "iem", "fallback": "spc"}


def config():
    row = SiteSetting.read(SETTING_KEY)
    value = row.value if row and isinstance(row.value, dict) else {}
    out = dict(DEFAULTS)
    if value.get("primary") in SOURCES:
        out["primary"] = value["primary"]
    if value.get("fallback") in set(SOURCES) | {""}:
        out["fallback"] = value["fallback"]
    if out["fallback"] == out["primary"]:
        out["fallback"] = ""
    return out


def save_config(primary, fallback, by=None):
    SiteSetting.objects.update_or_create(
        key=SETTING_KEY,
        defaults={"value": {"primary": primary, "fallback": fallback}, "updated_by": by},
    )
    return config()


def order(cfg=None):
    cfg = cfg or config()
    return [s for s in (cfg["primary"], cfg["fallback"]) if s]


def hosts(cfg=None):
    """The hosts the SPC feeds may call: the poll dispatcher skips them only when every one
    of these is paused."""
    from urllib.parse import urlsplit

    names = {
        "spc": urlsplit(settings.SPC_BASE_URL).hostname,
        "iem": urlsplit(settings.IEM_API_BASE).hostname,
    }
    return [names[s] for s in order(cfg)]


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


# --- outlooks -------------------------------------------------------------------------------

# kind -> (IEM outlook type, IEM day, [(cycle, days from the valid date, nominal issue UTC)]).
# Cycles are IEM's names for SPC's issuances (checked against IEM 2026-12-23); the issue
# time says when each is due (a few minutes are allowed for IEM to have it). Times are the
# earliest SPC has sent each one lately: early is harmless (IEM answers with nothing yet).
SCHEDULE = {
    "D1": ("C", 1, [(6, 0, "06:00"), (13, 0, "13:00"), (16, 0, "16:30"), (20, 0, "20:00"),
                    (1, 1, "01:00")]),
    "D2": ("C", 2, [(7, -1, "06:30"), (17, -1, "16:30")]),
    "D3": ("C", 3, [(8, -2, "07:30"), (20, -2, "18:30")]),
    "D48": ("C", 4, [(10, -3, "09:00"), (21, -3, "21:00")]),
    "FW1": ("F", 1, [(7, 0, "05:30"), (17, 0, "16:30")]),
    "FW2": ("F", 2, [(8, -1, "05:30"), (18, -1, "19:00")]),
}  # fmt: skip
IEM_LAG = timedelta(minutes=5)
# How often IEM is asked for outlooks at most, whatever the poll interval.
IEM_OUTLOOK_SECONDS = 300


def due_issuances(kind, now):
    """[(valid date, cycle, issue time)] due by now, newest first."""
    from datetime import UTC as utc

    _, _, cycles = SCHEDULE[kind]
    today = now.astimezone(utc).date()
    found = []
    for back in range(-4, 5):
        valid = today - timedelta(days=back)
        for cycle, offset, hhmm in cycles:
            hour, minute = map(int, hhmm.split(":"))
            issued = datetime.combine(
                valid + timedelta(days=offset), time(hour, minute), tzinfo=utc
            )
            if issued + IEM_LAG <= now:
                found.append((valid, cycle, issued))
    found.sort(key=lambda row: row[2], reverse=True)
    return found


# SPC's colours (from its own layers, 2023-2026), DN ranks and long labels.
CAT_STYLE = {
    "TSTM": (2, "#C1E9C1", "#55BB55"), "MRGL": (3, "#66A366", "#005500"),
    "SLGT": (4, "#FFE066", "#DDAA00"), "ENH": (5, "#FFA366", "#FF6600"),
    "MDT": (6, "#E06666", "#CC0000"), "HIGH": (8, "#EE99EE", "#CC00CC"),
}  # fmt: skip
PROB_STYLE = {
    "torn": {0.02: ("#79BA7A", "#1A731D"), 0.05: ("#C5A392", "#8B4726"),
             0.10: ("#FFE066", "#DDAA00"), 0.15: ("#E06666", "#CC0000"),
             0.30: ("#EE99EE", "#CC00CC"), 0.45: ("#B266FF", "#7F00FF"),
             0.60: ("#104E8B", "#00008B")},
    "severe": {0.05: ("#C5A392", "#8B4726"), 0.15: ("#FFE066", "#DDAA00"),
               0.30: ("#E06666", "#CC0000"), 0.45: ("#EE99EE", "#CC00CC"),
               0.60: ("#B266FF", "#7F00FF")},
    "d48": {0.15: ("#FFEB7F", "#FF9600"), 0.30: ("#FFA366", "#FF6600")},
}  # fmt: skip
FIRE_STYLE = {
    "ELEV": (5, "Elevated Fire Risk", "#FFBF80", "#FF7F00"),
    "CRIT": (8, "Critical Fire Risk", "#FF7F7F", "#FF0000"),
    "EXTM": (10, "Extremely Critical Fire Risk", "#FF7FFF", "#FF00FF"),
    "IDRT": (5, "Isolated Dry Thunderstorms", "#FFBF80", "#FF7F00"),
    "SDRT": (8, "Scattered Dry Thunderstorms", "#FF7F7F", "#FF0000"),
}
HATCH = ("#888888", "#000000")
HAZARD_NAMES = {"torn": "Tornado", "hail": "Hail", "wind": "Wind"}
LAYER_OF = {"CATEGORICAL": "cat", "TORNADO": "torn", "HAIL": "hail", "WIND": "wind"}


def _style(layer, threshold):
    """(DN, LABEL2, fill, stroke) for one area."""
    from .spc import CATEGORY_NAMES, hazard_label

    label = (threshold or "").strip().upper()
    if layer == "cat":
        dn, fill, stroke = CAT_STYLE.get(label, (1, *HATCH))
        name = CATEGORY_NAMES.get(label, label)
        return dn, name if name.endswith("Risk") else f"{name} Risk", fill, stroke
    if layer in ("windrh", "dryt"):
        dn, name, fill, stroke = FIRE_STYLE.get(label, (1, label, *HATCH))
        return dn, name, fill, stroke
    what, value = hazard_label(label)
    hazard = HAZARD_NAMES.get(layer, "Any Severe")
    if what == "sign":
        return 10, f"10% Significant {hazard} Risk", *HATCH
    if what == "cig":
        return 1 + value, f"{hazard} Conditional Intensity Group {value} Risk", *HATCH
    if what == "prob":
        scale = PROB_STYLE["torn" if layer == "torn" else "d48" if layer[0] == "d" else "severe"]
        fill, stroke = scale.get(round(value, 2), HATCH)
        return round(value * 100), f"{round(value * 100)}% {hazard} Risk", fill, stroke
    return 1, label, *HATCH


def _meta(props):
    """SPC's issuance fields from an IEM feature: ISSUE is when the product went out,
    VALID the start of its period (IEM's "issue"), EXPIRE the end."""
    return {
        "ISSUE_ISO": props.get("product_issue") or props.get("issue") or "",
        "VALID_ISO": props.get("issue") or "",
        "EXPIRE_ISO": props.get("expire") or "",
        "FORECASTER": "",
    }


def _layer(features, meta):
    if not features:
        empty = {"type": "GeometryCollection", "geometries": []}
        return {
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "geometry": empty,
                          "properties": {"DN": 0, "LABEL": "No Areas", "LABEL2": "", **meta}}],
        }  # fmt: skip
    return {"type": "FeatureCollection", "features": features}


def _layer_name(kind, category, day):
    category = (category or "").upper()
    if kind in ("FW1", "FW2"):
        return "dryt" if "DRY" in category else "windrh"
    if kind == "D48":
        return f"d{day}"
    if kind == "D3":
        return "cat" if category == "CATEGORICAL" else None
    return LAYER_OF.get(category)


def to_layers(kind, collections):
    """SPC-style layers {name: FeatureCollection} from IEM outlooks ({day: collection})."""
    from .spc import OUTLOOK_LAYERS

    grouped = {name: [] for name in OUTLOOK_LAYERS[kind]}
    meta = {}
    for day, collection in collections.items():
        for feature in (collection or {}).get("features", []):
            props = feature.get("properties") or {}
            meta = meta or _meta(props)
            name = _layer_name(kind, props.get("category"), day)
            if name not in grouped or not props.get("threshold"):
                continue  # an issuance with no areas, or a layer SPC's kind doesn't have
            label = str(props["threshold"]).strip().upper()
            dn, label2, fill, stroke = _style(name, label)
            grouped[name].append(
                {
                    "type": "Feature",
                    "geometry": feature.get("geometry"),
                    "properties": {
                        "DN": dn,
                        "LABEL": label,
                        "LABEL2": label2,
                        "fill": fill,
                        "stroke": stroke,
                        **_meta(props),
                    },
                }  # fmt: skip
            )
    if not meta:
        return None
    for features in grouped.values():
        features.sort(key=lambda f: f["properties"]["DN"])
    return {name: _layer(features, meta) for name, features in grouped.items()}


def _done_key(kind):
    return f"sss:spc:iem:done:{kind}"


def iem_outlook(client, kind, now):
    """The newest due issuance of an outlook from IEM, as SPC-style layers, with a callback
    that marks it stored: (layers, mark_done). (None, None) when there's nothing new."""
    outlook_type, first_day, _ = SCHEDULE[kind]
    done = _redis().get(_done_key(kind))
    for valid, cycle, _issued in due_issuances(kind, now)[:2]:
        tag = f"{valid}:{cycle}"
        if tag == done:
            return None, None  # the newest IEM has is stored already
        collections = {}
        for day in [first_day] if kind != "D48" else list(range(4, 9)):
            collections[day] = client.get_json(
                "/api/1/nws/spc_outlook.geojson",
                {"day": day, "valid": (valid + timedelta(days=day - first_day)).isoformat(),
                 "cycle": cycle, "outlook_type": outlook_type},
            )  # fmt: skip
            if day == first_day and not (collections[day] or {}).get("features"):
                break  # IEM hasn't this one (yet)
        layers = to_layers(kind, collections)
        if layers:
            return layers, lambda tag=tag: _redis().set(_done_key(kind), tag, ex=7 * 86400)
    return None, None


# SPC's own outlook files: checked every poll from 15 minutes before a scheduled issuance to
# 45 minutes after it (busy days run late), otherwise once an hour per outlook.
SPC_WINDOW = (timedelta(minutes=15), timedelta(minutes=45))
SPC_OFF_SCHEDULE_SECONDS = 3600


def in_issuance_window(kind, now):
    """True when one of the outlook's scheduled issuances is due about now."""
    before, after = SPC_WINDOW
    today = now.astimezone(UTC).date()
    for back in range(-4, 5):
        valid = today - timedelta(days=back)
        for _cycle, offset, hhmm in SCHEDULE[kind][2]:
            hour, minute = map(int, hhmm.split(":"))
            issued = datetime.combine(
                valid + timedelta(days=offset), time(hour, minute), tzinfo=UTC
            )
            if issued - before <= now <= issued + after:
                return True
    return False


def spc_outlook_due(kind, now):
    """Whether to ask SPC for this outlook now: around an issuance, or hourly otherwise."""
    if in_issuance_window(kind, now):
        return True
    return bool(_redis().set(f"sss:spc:check:{kind}", now.isoformat(), nx=True,
                             ex=SPC_OFF_SCHEDULE_SECONDS))  # fmt: skip


def iem_outlooks_due(now):
    """True at most every IEM_OUTLOOK_SECONDS (IEM is asked for outlooks no more often)."""
    return bool(_redis().set("sss:spc:iem:outlooks", now.isoformat(), nx=True,
                             ex=IEM_OUTLOOK_SECONDS))  # fmt: skip


# --- Mesoscale Discussions ------------------------------------------------------------------


MD_BACKSTOP_SECONDS = 600
NWWS_FRESH_SECONDS = 180  # the nwws service refreshes its status every minute while connected


def nwws_carrying_mds(now=None):
    """True while the nwws service is connected and products are arriving."""
    from apps.core import status

    feed = status.feeds().get("nwws") or {}
    if not feed.get("ok") or not str(feed.get("detail", "")).startswith("Connected"):
        return False
    try:
        at = datetime.fromisoformat(feed["at"])
    except (KeyError, TypeError, ValueError):
        return False
    return ((now or datetime.now(UTC)) - at).total_seconds() < NWWS_FRESH_SECONDS


def md_poll_due(now=None):
    """Every poll while NWWS-OI is down; every MD_BACKSTOP_SECONDS while it's pushing MDs."""
    if not nwws_carrying_mds(now):
        return True
    return bool(_redis().set("sss:spc:md-backstop", "1", nx=True, ex=MD_BACKSTOP_SECONDS))


def iem_mds(client):
    """{MD number: IEM product id} for the MDs valid now."""
    data = client.get_json("/api/1/nws/spc_mcd.geojson") or {}
    out = {}
    for feature in data.get("features", []):
        props = feature.get("properties") or {}
        if props.get("num") and props.get("product_id"):
            out[int(props["num"])] = props["product_id"]
    return out


def iem_md_page(client, product_id):
    """An MD's text from IEM, wrapped like SPC's page so parse_md reads it."""
    text = client.get_text(f"/api/1/nwstext/{product_id}")
    return f"<pre>{html.escape(text or '')}</pre>"
