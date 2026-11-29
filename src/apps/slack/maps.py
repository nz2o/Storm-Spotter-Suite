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
