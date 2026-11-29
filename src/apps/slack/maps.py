"""Map images for Slack posts (FR-43, FR-4): OpenStreetMap tiles + the alert polygon/point.

Rendering needs outbound access to the tile server (MAP_TILE_URL). Any failure returns
None and the post goes out without an image rather than not at all.
"""

import io
import logging
import uuid
from pathlib import Path

from django.conf import settings
from staticmap import CircleMarker, Polygon, StaticMap

logger = logging.getLogger(__name__)

WIDTH, HEIGHT = 800, 500
# Simple per-event colours; the full NWS hazard palette is FR-88 (MVP3).
COLORS = {
    "Tornado Warning": "#FF0000",
    "Tornado Watch": "#FFFF00",
    "Severe Thunderstorm Warning": "#FFA500",
    "Severe Thunderstorm Watch": "#DB7093",
    "Flash Flood Warning": "#8B0000",
    "Flood Warning": "#00FF00",
    "Special Marine Warning": "#FFA500",
}
DEFAULT_COLOR = "#1E90FF"
TILE_HEADERS = {"User-Agent": "storm-spotter-suite/0.1 (map images)"}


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


def render_alert_png(geom, event_name):
    if geom is None:
        return None
    color = COLORS.get(event_name, DEFAULT_COLOR)
    try:
        static_map = _map()
        for polygon in geom:
            static_map.add_polygon(Polygon(list(polygon.exterior_ring.coords), color + "55", color))
        return _png(static_map)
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


def _draw_outlines(static_map, image, boundaries, color="#000000", width=3):
    """Draw CWA outlines on top of a rendered map.

    staticmap draws polygons after lines on the same layer without blending, so a filled
    risk area would paint over a Line; drawing on the finished image keeps outlines on top.
    Relies on staticmap 0.5.x projection helpers.
    """
    import staticmap as sm
    from PIL import ImageDraw

    draw = ImageDraw.Draw(image)
    for boundary in boundaries:
        for polygon in boundary:
            points = [
                (
                    static_map._x_to_px(sm.staticmap._lon_to_x(lon, static_map.zoom)),
                    static_map._y_to_px(sm.staticmap._lat_to_y(lat, static_map.zoom)),
                )
                for lon, lat in polygon.exterior_ring.coords
            ]
            draw.line(points, fill=color, width=width, joint="curve")
    return image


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
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()
    except Exception:
        logger.exception("Outlook map render failed")
        return None
