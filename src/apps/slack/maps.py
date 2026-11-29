"""Map images for Slack posts (FR-43, FR-4): OpenStreetMap tiles + the alert polygon/point.

Rendering needs outbound access to the tile server (MAP_TILE_URL). Any failure returns
None and the post goes out without an image rather than not at all.
"""

import io
import json
import logging
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from staticmap import CircleMarker, Polygon, StaticMap

logger = logging.getLogger(__name__)

WIDTH, HEIGHT = 800, 500
TILE_HEADERS = {"User-Agent": "storm-spotter-suite/0.1 (map images)"}
_HAZARD_COLORS_FILE = (
    Path(__file__).resolve().parent.parent / "alerts" / "data" / "nws_hazard_colors.json"
)


@dataclass(frozen=True)
class HazardStyle:
    fill: str  # #RRGGBBAA
    outline: str  # #RRGGBB
    width: int
    dashed: bool


DEFAULT_HAZARD_HEX = "#808080"


@lru_cache(maxsize=1)
def hazard_colors():
    """Official NWS hazard colours by event name (lower-case), from weather.gov/help-map."""
    data = json.loads(_HAZARD_COLORS_FILE.read_text())
    return {h["event"].lower(): h for h in data["hazards"]}


def nws_default_color(event_name):
    """NWS's published colour for an event type (reset target in Config), or None."""
    entry = hazard_colors().get((event_name or "").lower())
    return entry["hex"] if entry else None


def hazard_style(event_name, storm_based, color=None):
    """Map styling for an alert (FR-88). Colours are NWS's official hazard colours; line and
    shading follow common warning-display practice:
      - storm-based warnings (the alert has its own polygon): thick outline, light fill
      - watches: dashed outline, medium fill
      - county/zone-based products: shaded area, thin outline
    """
    # The configured colour (alerts_event_type.color_hex, editable in Config) wins.
    color = (color or nws_default_color(event_name) or DEFAULT_HAZARD_HEX).upper()
    if storm_based:
        return HazardStyle(fill=color + "33", outline=color, width=5, dashed=False)
    if (event_name or "").lower().endswith("watch"):
        return HazardStyle(fill=color + "55", outline=color, width=4, dashed=True)
    return HazardStyle(fill=color + "77", outline=color, width=2, dashed=False)


def _map():
    return StaticMap(
        WIDTH, HEIGHT, padding_x=40, padding_y=40,
        url_template=settings.MAP_TILE_URL, headers=TILE_HEADERS, tile_request_timeout=10,
    )  # fmt: skip


def _png(static_map):
    image = static_map.render()
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render_alert_png(geom, event_name, storm_based=False, color=None):
    """Alert area in the official NWS hazard colour, styled by kind of product (FR-88)."""
    if geom is None:
        return None
    style = hazard_style(event_name, storm_based, color)
    try:
        static_map = _map()
        for polygon in geom:
            static_map.add_polygon(Polygon(list(polygon.exterior_ring.coords), style.fill, None))
        image = static_map.render()
        rings = [polygon.exterior_ring.coords for polygon in geom]
        _draw_rings(static_map, image, rings, style.outline, style.width, dashed=style.dashed)
        return _png_image(image)
    except Exception:
        logger.exception("Alert map render failed")
        return None


def render_point_png(point, color="#FF00FF"):
    try:
        static_map = _map()
        static_map.add_marker(CircleMarker((point.x, point.y), "#FFFFFF", 18))
        static_map.add_marker(CircleMarker((point.x, point.y), color, 12))
        return _png(static_map)
    except Exception:
        logger.exception("Point map render failed")
        return None


def publish_png(png):
    """Save a PNG under MEDIA_ROOT/relay-maps and return its public URL (webhook mode)."""
    directory = Path(settings.MEDIA_ROOT) / "relay-maps"
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.png"
    (directory / name).write_bytes(png)
    return f"{settings.PUBLIC_BASE_URL}/relay-maps/{name}"


SPC_LAYER_ORDER = {
    "D1": ["cat"], "D2": ["cat"], "D3": ["cat"],
    "D48": ["d4", "d5", "d6", "d7", "d8"], "FW1": ["windrh", "dryt"], "FW2": ["windrh", "dryt"],
}  # fmt: skip


def _px(static_map, lon, lat):
    import staticmap as sm

    return (
        static_map._x_to_px(sm.staticmap._lon_to_x(lon, static_map.zoom)),
        static_map._y_to_px(sm.staticmap._lat_to_y(lat, static_map.zoom)),
    )


def _dashes(points, dash=14, gap=9):
    """Split a polyline into dash segments of `dash` px separated by `gap` px."""
    segments, current, drawn, on = [], [points[0]], 0.0, True
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
        position = 0.0
        while length - position > 0:
            limit = dash if on else gap
            step = min(limit - drawn, length - position)
            position += step
            drawn += step
            t = position / length if length else 1.0
            point = (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
            if on:
                current.append(point)
            if drawn >= limit:
                if on and len(current) > 1:
                    segments.append(current)
                on, drawn, current = not on, 0.0, [point]
    if on and len(current) > 1:
        segments.append(current)
    return segments


def _draw_rings(static_map, image, rings, color, width, dashed=False, halo="#202020"):
    """Draw polygon outlines on top of a rendered map.

    staticmap draws polygons after lines on the same layer without blending, so a filled
    area would paint over a Line; drawing on the finished image keeps outlines on top. A
    thin dark halo keeps pale hazard colours (e.g. Tornado Watch yellow) visible on light
    map tiles. Relies on staticmap 0.5.x projection helpers.
    """
    from PIL import ImageDraw

    draw = ImageDraw.Draw(image)
    for ring in rings:
        points = [_px(static_map, lon, lat) for lon, lat in ring]
        parts = _dashes(points) if dashed else [points]
        for part in parts:
            if halo:
                draw.line(part, fill=halo, width=width + 2, joint="curve")
        for part in parts:
            draw.line(part, fill=color, width=width, joint="curve")
    return image


def _draw_outlines(static_map, image, boundaries, color="#000000", width=3):
    """CWA outlines (solid black, no halo) on top of a rendered map."""
    rings = [polygon.exterior_ring.coords for boundary in boundaries for polygon in boundary]
    return _draw_rings(static_map, image, rings, color, width, halo=None)


def _png_image(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render_outlook_png(product, boundaries, margin_degrees=1.5):
    """SPC risk areas in SPC's colours, clipped to the CWAs' region, with CWA outlines."""
    from django.contrib.gis.geos import Polygon as GeosPolygon

    from apps.alerts.spc import layer_features

    if not boundaries:
        return None
    try:
        xmin, ymin, xmax, ymax = boundaries[0].extent
        for boundary in boundaries[1:]:
            bx0, by0, bx1, by1 = boundary.extent
            xmin, ymin, xmax, ymax = min(xmin, bx0), min(ymin, by0), max(xmax, bx1), max(ymax, by1)
        view = GeosPolygon.from_bbox(
            (
                xmin - margin_degrees,
                ymin - margin_degrees,
                xmax + margin_degrees,
                ymax + margin_degrees,
            )
        )
        static_map = _map()
        # Frame the map on the CWA region: zoom/centre from an invisible polygon over it...
        static_map.add_polygon(Polygon(list(view.exterior_ring.coords), None, None))
        zoom = static_map._calculate_zoom()
        center = ((xmin + xmax) / 2, (ymin + ymax) / 2)
        # ...then clip risk areas generously, so the cut edges fall outside the frame.
        clip = GeosPolygon.from_bbox((xmin - 15, ymin - 15, xmax + 15, ymax + 15))
        clip.srid = 4326
        for name in SPC_LAYER_ORDER.get(product.kind, []):
            features = sorted(layer_features(product.raw.get(name)), key=lambda f: f[0]["DN"])
            for props, geom in features:
                clipped = geom.intersection(clip)
                if clipped.empty:
                    continue
                parts = (
                    clipped
                    if clipped.geom_type in ("MultiPolygon", "GeometryCollection")
                    else [clipped]
                )
                fill = (props.get("fill") or "#FFD700") + "99"
                stroke = props.get("stroke") or "#806C00"
                for part in parts:
                    if part.geom_type == "Polygon":
                        static_map.add_polygon(
                            Polygon(list(part.exterior_ring.coords), fill, stroke)
                        )
        image = static_map.render(zoom=zoom, center=center)
        _draw_outlines(static_map, image, boundaries)
        return _png_image(image)
    except Exception:
        logger.exception("Outlook map render failed")
        return None
