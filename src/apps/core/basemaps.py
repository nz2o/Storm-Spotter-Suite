"""Base maps for the live maps (FR-93): Roads, Satellite and Topographic.

Roads is MAP_TILE_URL (and MAP_TILE_URL_DARK), as before. Satellite and Topographic each
have a preferred source and a fallback, chosen in Config → Map → Base maps (stored in
core_site_setting "map.basemaps"). The map switches to the fallback when the preferred
source won't load (live-map.js). Either can be a custom tile URL, and a base map can be
turned off.

Built-in sources:
- USGS The National Map: imagery and topo, public domain, United States only, tiles to
  zoom 16 (the map enlarges them past that).
- Esri World Imagery: worldwide, to zoom 19; free use needs Esri's attribution (shown) and
  is under Esri's terms.
- OpenTopoMap: worldwide topo, to zoom 17, CC-BY-SA; a volunteer server, light use only.
"""

from django.conf import settings

from .models import SiteSetting

KEY = "map.basemaps"
MAX_ZOOM = 18

SOURCES = {
    "satellite": {
        "usgs": {
            "label": "USGS imagery (public domain, US only)",
            "url": "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/"
            "MapServer/tile/{z}/{y}/{x}",
            "attribution": "Imagery: USGS The National Map",
            "native": 16,
        },
        "esri": {
            "label": "Esri World Imagery (worldwide; Esri's terms)",
            "url": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/"
            "MapServer/tile/{z}/{y}/{x}",
            "attribution": "Imagery: Esri, Maxar, Earthstar Geographics, and the GIS User "
            "Community",
            "native": 19,
        },
    },
    "topo": {
        "usgs": {
            "label": "USGS Topo (public domain, US only)",
            "url": "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/"
            "tile/{z}/{y}/{x}",
            "attribution": "Map: USGS The National Map",
            "native": 16,
        },
        "opentopomap": {
            "label": "OpenTopoMap (worldwide, CC-BY-SA)",
            "url": "https://tile.opentopomap.org/{z}/{x}/{y}.png",
            "attribution": "Map: © OpenStreetMap contributors, SRTM | style: © OpenTopoMap "
            "(CC-BY-SA)",
            "native": 17,
        },
    },
}
NAMES = {"satellite": "Satellite", "topo": "Topographic"}
DEFAULTS = {
    "satellite": {"primary": "usgs", "fallback": "esri", "url": "", "attribution": ""},
    "topo": {"primary": "usgs", "fallback": "opentopomap", "url": "", "attribution": ""},
}
CUSTOM, NONE = "custom", ""


def choices(kind):
    """[(value, label)] for a base map's preferred source (fallback adds "none")."""
    return [(k, s["label"]) for k, s in SOURCES[kind].items()] + [
        (CUSTOM, "Custom tile URL (below)")
    ]


def clean_url(url):
    """A tile URL template: https, with {z}, {x} and {y}. "" if it isn't one."""
    url = (url or "").strip()
    if not url.startswith("https://") or len(url) > 500:
        return ""
    if not all(part in url for part in ("{z}", "{x}", "{y}")):
        return ""
    return url


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    saved = row.value if row and isinstance(row.value, dict) else {}
    out = {}
    for kind, default in DEFAULTS.items():
        mine = saved.get(kind) if isinstance(saved.get(kind), dict) else {}
        value = {**default, **{k: v for k, v in mine.items() if k in default}}
        allowed = set(SOURCES[kind]) | {CUSTOM}
        if value["primary"] not in allowed | {"off"}:
            value["primary"] = default["primary"]
        if value["fallback"] not in allowed | {NONE}:
            value["fallback"] = default["fallback"]
        value["url"] = clean_url(value["url"])
        value["attribution"] = str(value["attribution"] or "")[:300]
        out[kind] = value
    return out


def save(values, by=None):
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": values, "updated_by": by})
    return get()


def _source(kind, code, value):
    if code == CUSTOM:
        if not value["url"]:
            return None
        return {"url": value["url"], "attribution": value["attribution"], "native": MAX_ZOOM}
    source = SOURCES[kind].get(code)
    return {k: source[k] for k in ("url", "attribution", "native")} if source else None


def for_map():
    """What the live map offers: [{key, label, url, attribution, native, fallback?}], Roads
    first. A base map that's off (or a custom one with no URL) is left out."""
    out = [
        {
            "key": "roads",
            "label": "Roads",
            "url": settings.MAP_TILE_URL,
            "attribution": settings.MAP_TILE_ATTRIBUTION,
            "native": MAX_ZOOM,
        }
    ]
    for kind, value in get().items():
        if value["primary"] == "off":
            continue
        primary = _source(kind, value["primary"], value)
        fallback = _source(kind, value["fallback"], value) if value["fallback"] else None
        if fallback and primary and fallback["url"] == primary["url"]:
            fallback = None
        if primary is None:
            primary, fallback = fallback, None
        if primary is None:
            continue
        out.append({"key": kind, "label": NAMES[kind], **primary, "fallback": fallback})
    return out
