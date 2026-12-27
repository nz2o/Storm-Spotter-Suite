"""Map images for Slack posts (FR-43, FR-4): OpenStreetMap tiles, optional radar, and the
alert polygon/point.

Rendering needs outbound access to the tile server (MAP_TILE_URL). Any failure returns
None and the post goes out without an image rather than not at all.
"""

import contextlib
import io
import json
import logging
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont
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


# Base map tiles, and the hybrids' road and place-name tiles, are kept a week for map images:
# the same area is drawn again with each update to an alert, and OpenStreetMap's tile policy
# asks for tiles to be kept at least that long. Radar tiles change and aren't kept.
TILE_CACHE_SECONDS = 7 * 86400


def _tile_key(url):
    import hashlib

    return "sss:tile:" + hashlib.sha256(url.encode()).hexdigest()  # keys in URLs stay out


def _tile_redis():
    import redis

    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3)


def cached_tile(url):
    """A kept tile's bytes, or None. A Redis problem just means no cache."""
    import redis

    try:
        return _tile_redis().get(_tile_key(url))
    except redis.RedisError:
        return None


def keep_tile(url, content):
    import redis

    if not content:
        return
    try:
        _tile_redis().setex(_tile_key(url), TILE_CACHE_SECONDS, content)
    except redis.RedisError:
        pass


class _KeptTilesMap(StaticMap):
    """staticmap's StaticMap, asking the tile server only for tiles not kept already."""

    def get(self, url, **kwargs):
        content = cached_tile(url)
        if content is not None:
            return 200, content
        status_code, content = StaticMap.get(self, url, **kwargs)
        if status_code == 200:
            keep_tile(url, content)
        return status_code, content


def _map(url_template=None):
    return _KeptTilesMap(
        WIDTH, HEIGHT, padding_x=40, padding_y=40,
        url_template=url_template or settings.MAP_TILE_URL, headers=TILE_HEADERS,
        tile_request_timeout=10,
    )  # fmt: skip


def _render(static_map, **kwargs):
    """static_map.render(), without its per-tile prints. staticmap prints "request failed"
    for each tile that doesn't load and retries them (three rounds, then it raises); under
    Celery each print became a warning in Config → Status. One summary line instead; a
    render that still fails raises as before, for the caller (the alert map tries the next
    base map)."""
    from urllib.parse import urlsplit

    printed = io.StringIO()
    done = False
    try:
        with contextlib.redirect_stdout(printed):
            image = static_map.render(**kwargs)
        done = True
        return image
    finally:
        failed = [line for line in printed.getvalue().splitlines() if "request failed" in line]
        if failed:
            host = urlsplit(failed[0].rsplit(" ", 1)[-1]).hostname or "the tile server"
            outcome = "loaded on retry" if done else "gave up"
            logger.info("Map tiles: %d request(s) to %s failed (%s)", len(failed), host, outcome)


def _darken(image):
    """Light road tiles made dark, like the live map's dark mode (invert, turn the hues back,
    then a little dimmer, flatter and greyer)."""
    from PIL import ImageEnhance, ImageOps

    rgb = ImageOps.invert(image.convert("RGB"))
    h, s, v = rgb.convert("HSV").split()
    h = h.point(lambda x: (x + 128) % 256)
    rgb = Image.merge("HSV", (h, s, v)).convert("RGB")
    rgb = ImageEnhance.Brightness(rgb).enhance(0.92)
    rgb = ImageEnhance.Contrast(rgb).enhance(0.88)
    rgb = ImageEnhance.Color(rgb).enhance(0.55)
    out = rgb.convert("RGBA")
    out.putalpha(image.getchannel("A") if image.mode == "RGBA" else 255)
    return out


def _alert_base(frame):
    """(static_map, image, source) for the Slack alert map in the chosen style (Config → Map
    → Base maps), trying each source in turn; raises if none would draw."""
    from apps.core import basemaps

    try:
        sources, _label = basemaps.alert_map_sources()
    except Exception:  # noqa: BLE001  the setting can't be read: plain Roads still goes out
        logger.warning("Alert map style unavailable; using Roads", exc_info=True)
        sources = [{**basemaps._roads(), "overlays": []}]
    last = None
    for source in sources:
        static_map = _map(source["url"])
        static_map.add_polygon(Polygon(list(frame.exterior_ring.coords), None, None))
        zoom = min(static_map._calculate_zoom(), source["native"])
        center = ((frame.extent[0] + frame.extent[2]) / 2, (frame.extent[1] + frame.extent[3]) / 2)
        try:
            image = _render(static_map, zoom=zoom, center=center).convert("RGBA")
        except Exception as exc:  # noqa: BLE001  tiles that won't load: the next source
            logger.info("Alert map base %s unavailable: %s", source["url"], exc)
            last = exc
            continue
        if source["darken"]:
            image = _darken(image)
        return static_map, image, source
    raise last or RuntimeError("no base map")


def _png(static_map):
    image = _render(static_map)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render_alert_png(
    geom, event_name, storm_based=False, color=None, radar=None, temps=None, placefiles=None,
    points=None,
):  # fmt: skip
    """Alert map: OSM base, optional radar under the polygon, the polygon in its hazard style
    (FR-88), and for heat/cold alerts city temperature labels.

    radar: apps.alerts.radar.RadarLayer or None. temps: list from temps.city_temperatures.
    placefiles: site-wide placefiles to draw over the radar (apps.placefiles.draw).
    points: who and what is inside ([{"lat", "lon", "kind"}], apps.whereabouts.inside), drawn
    as dots: people green, FCC licensees amber, places white.
    Radar or label problems degrade to a plain map; only a base-map failure returns None.
    """
    if geom is None:
        return None
    style = hazard_style(event_name, storm_based, color)
    try:
        frame = _frame(geom, temps)
        static_map, image, base = _alert_base(frame)

        caption = None
        layer = radar
        while layer is not None:  # e.g. IEM, then the NWS GeoServer if no IEM tile came
            if layer.render is not None:
                try:
                    overlay = layer.render(static_map)
                except Exception:  # noqa: BLE001  a failed drawing just means no radar
                    logger.warning("Radar drawing failed", exc_info=True)
                    overlay = None
            else:
                overlay = _overlay_tiles(static_map, layer.tile_url)
            if overlay is not None:
                image = Image.alpha_composite(image, _fade(overlay, settings.RADAR_OPACITY))
                caption = f"{layer.caption} · {layer.attribution}"
                break
            layer = layer.fallback

        # Hybrids: roads and place names over the topographic or satellite tiles (and the
        # radar), so the towns and roads stay readable.
        credits = []
        if base["overlays"]:
            from apps.core import basemaps

            for url in base["overlays"]:
                overlay = _overlay_tiles(static_map, url, what="road tile", keep=True)
                if overlay is not None:
                    image = Image.alpha_composite(image, overlay)
                    if basemaps.ROAD_OVERLAY_CREDIT not in credits:
                        credits.append(basemaps.ROAD_OVERLAY_CREDIT)
            credits.insert(0, base["attribution"])

        drawn = []
        if placefiles:
            from apps.placefiles import draw as placefile_draw

            try:
                drawn = placefile_draw.draw(static_map, image, placefiles)
            except Exception:  # noqa: BLE001  placefiles never stop the map going out
                logger.warning("Placefiles not drawn", exc_info=True)

        # With radar underneath, keep the fill light so the radar stays readable.
        fill = style.fill if caption is None else style.outline + "26"
        image = _fill_polygons(static_map, image, geom, fill)
        rings = [polygon.exterior_ring.coords for polygon in geom]
        _draw_rings(static_map, image, rings, style.outline, style.width, dashed=style.dashed)
        if temps:
            _draw_temperature_labels(static_map, image, temps)
        if points:
            _draw_points(static_map, image, points)
        if drawn:
            caption = (caption + " · " if caption else "") + "Placefiles: " + ", ".join(drawn)
        if credits:
            caption = (caption + " · " if caption else "") + " · ".join(c for c in credits if c)
        if caption:
            _draw_caption(image, caption)
        return _png_image(image.convert("RGB"))
    except Exception:
        logger.exception("Alert map render failed")
        return None


def _frame(geom, temps=None, pad_fraction=0.2, min_pad=0.002, min_span=0.02):
    """Map frame: the alert area (plus temperature-label points), padded in proportion, so
    any warning, however small, fills the map (owner requests 2026-12-19); at least
    min_span degrees each way (about 2 km) so a pinpoint one doesn't zoom to rooftops."""
    from django.contrib.gis.geos import MultiPoint
    from django.contrib.gis.geos import Point as GeosPoint
    from django.contrib.gis.geos import Polygon as GeosPolygon

    xmin, ymin, xmax, ymax = geom.extent
    if temps:
        points = MultiPoint(*[GeosPoint(t["lon"], t["lat"]) for t in temps])
        px0, py0, px1, py1 = points.extent
        xmin, ymin, xmax, ymax = min(xmin, px0), min(ymin, py0), max(xmax, px1), max(ymax, py1)
    pad_x = max((xmax - xmin) * pad_fraction, min_pad, (min_span - (xmax - xmin)) / 2)
    pad_y = max((ymax - ymin) * pad_fraction, min_pad, (min_span - (ymax - ymin)) / 2)
    return GeosPolygon.from_bbox((xmin - pad_x, ymin - pad_y, xmax + pad_x, ymax + pad_y))


def _tile_bbox(z, x, y):
    """A tile's Web Mercator (EPSG:3857) box, "minx,miny,maxx,maxy", for WMS."""
    half = 20037508.342789244
    size = 2 * half / 2**z
    return f"{-half + x * size},{half - (y + 1) * size},{-half + (x + 1) * size},{half - y * size}"


def _overlay_tiles(static_map, url_template, what="radar tile", keep=False):
    """Fetch XYZ tiles covering the rendered map and assemble them into an RGBA layer
    aligned with it. None if no tile could be fetched. A WMS template takes {bbox} (Web
    Mercator metres) in place of {z}/{x}/{y}."""
    import math

    import httpx

    tile = static_map.tile_size
    layer = Image.new("RGBA", (static_map.width, static_map.height), (0, 0, 0, 0))
    x_min = math.floor(static_map.x_center - (0.5 * static_map.width / tile))
    x_max = math.ceil(static_map.x_center + (0.5 * static_map.width / tile))
    y_min = math.floor(static_map.y_center - (0.5 * static_map.height / tile))
    y_max = math.ceil(static_map.y_center + (0.5 * static_map.height / tile))
    from apps.core import upstream

    limit = 2**static_map.zoom
    fetched = 0
    host = httpx.URL(url_template.format(z=0, x=0, y=0, bbox="0,0,0,0")).host
    if upstream.cooldown_remaining(host):
        logger.info("%s skipped: %s is cooling down after a rate limit", what, host)
        return None
    with httpx.Client(headers=TILE_HEADERS, timeout=10, follow_redirects=True) as client:
        for tx in range(x_min, x_max):
            for ty in range(y_min, y_max):
                if not 0 <= ty < limit:
                    continue
                url = url_template.format(
                    z=static_map.zoom,
                    x=tx % limit,
                    y=ty,
                    bbox=_tile_bbox(static_map.zoom, tx % limit, ty),
                )
                position = (round(static_map._x_to_px(tx)), round(static_map._y_to_px(ty)))
                content = cached_tile(url) if keep else None
                if content is not None:
                    try:
                        piece = Image.open(io.BytesIO(content)).convert("RGBA")
                    except Exception:  # noqa: BLE001  a bad kept tile: fetch it again
                        piece = None
                    if piece is not None:
                        layer.paste(piece, position, piece)
                        fetched += 1
                        continue
                try:
                    response = client.get(url)
                except httpx.TransportError as exc:
                    upstream.record(host, "timeout", detail=what)
                    logger.info("%s %s unavailable: %s", what, url, exc)
                    continue
                upstream.record(
                    host,
                    upstream.outcome_for_status(response.status_code),
                    retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
                    detail=what,
                )
                if response.status_code == 429:
                    break  # stop hammering; the map goes out with what we have
                try:
                    response.raise_for_status()
                    piece = Image.open(io.BytesIO(response.content)).convert("RGBA")
                except Exception as exc:
                    logger.info("%s %s unavailable: %s", what, url, exc)
                    continue
                if keep:
                    keep_tile(url, response.content)
                layer.paste(piece, position, piece)
                fetched += 1
    return layer if fetched else None


def _fade(layer, opacity):
    alpha = layer.getchannel("A").point(lambda value: round(value * max(0.0, min(opacity, 1.0))))
    layer.putalpha(alpha)
    return layer


def _fill_polygons(static_map, image, geom, fill):
    """Blend polygon fills onto the image (staticmap's own fill doesn't blend)."""
    if not fill:
        return image
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for polygon in geom:
        points = [_px(static_map, lon, lat) for lon, lat in polygon.exterior_ring.coords]
        draw.polygon(points, fill=fill)
        for hole in polygon[1:]:
            draw.polygon([_px(static_map, lon, lat) for lon, lat in hole.coords], fill=(0, 0, 0, 0))
    return Image.alpha_composite(image, layer)


def _font(size):
    return ImageFont.load_default(size=size)


def _draw_caption(image, text):
    draw = ImageDraw.Draw(image)
    font = _font(14)
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    pad = 6
    box = (
        8,
        image.height - (bottom - top) - 2 * pad - 8,
        8 + (right - left) + 2 * pad,
        image.height - 8,
    )
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rounded_rectangle(box, radius=4, fill=(15, 20, 30, 200))
    image.alpha_composite(overlay)
    ImageDraw.Draw(image).text((box[0] + pad, box[1] + pad - top), text, font=font, fill="#FFFFFF")


def _draw_points(static_map, image, points):
    """Dots for who and what is inside the alert: people green, FCC licensees (at their
    license address) amber and smaller, places white."""
    draw = ImageDraw.Draw(image)
    order = {"fcc": 0, "place": 1, "person": 2}  # people on top
    for p in sorted(points, key=lambda p: order.get(p["kind"], 1)):
        x, y = _px(static_map, p["lon"], p["lat"])
        fill = {"person": "#22C55E", "fcc": "#F59E0B"}.get(p["kind"], "#FFFFFF")
        r = 5 if p["kind"] == "fcc" else 7
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill, outline="#101010", width=2)


def _draw_temperature_labels(static_map, image, temps):
    """City dots with temperature labels, placed to avoid overlapping each other or running
    off the image: try right, left, above, below; skip the text if none fits."""
    from apps.alerts.temps import label

    draw = ImageDraw.Draw(image)
    font = _font(15)
    taken = []
    width, height = image.size

    def fits(box):
        x0, y0, x1, y1 = box
        if x0 < 2 or y0 < 2 or x1 > width - 2 or y1 > height - 2:
            return False
        return all(x1 < a0 or x0 > a1 or y1 < b0 or y0 > b1 for a0, b0, a1, b1 in taken)

    for entry in temps:
        x, y = _px(static_map, entry["lon"], entry["lat"])
        draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill="#FFFFFF", outline="#202020", width=2)
        taken.append((x - 6, y - 6, x + 6, y + 6))
    for entry in temps:
        x, y = _px(static_map, entry["lon"], entry["lat"])
        text = label(entry)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font, stroke_width=3)
        w, h = right - left, bottom - top
        for ox, oy in ((10, -h // 2), (-10 - w, -h // 2), (-w // 2, -12 - h), (-w // 2, 12)):
            box = (x + ox, y + oy, x + ox + w, y + oy + h)
            if fits(box):
                draw.text(
                    (box[0] - left, box[1] - top), text, font=font, fill="#FFFFFF",
                    stroke_width=3, stroke_fill="#202020",
                )  # fmt: skip
                taken.append(box)
                break


def render_point_png(point, color="#FF00FF", icon=None):
    """A report's map: a dot in the hazard colour, or (with icon, from
    apps.reports.icons.choose) its report-type icon ringed in that colour."""
    try:
        static_map = _map()
        if icon is None:
            static_map.add_marker(CircleMarker((point.x, point.y), "#FFFFFF", 18))
            static_map.add_marker(CircleMarker((point.x, point.y), color, 12))
            return _png(static_map)
        static_map.add_marker(CircleMarker((point.x, point.y), "#00000000", 1))  # frames it
        image = _render(static_map).convert("RGBA")
        from apps.reports import icons

        badge = icons.badge(icon, 40, ring=color)
        x, y = _px(static_map, point.x, point.y)
        image.alpha_composite(badge, (int(x - badge.width / 2), int(y - badge.height / 2)))
        return _png_image(image.convert("RGB"))
    except Exception:
        logger.exception("Point map render failed")
        return None


def purge_published(days=60):
    """Delete published map images older than `days` (Slack keeps its own copy of what it
    showed). Returns how many went."""
    import time

    directory = Path(settings.MEDIA_ROOT) / "relay-maps"
    if not directory.is_dir():
        return 0
    cutoff, gone = time.time() - days * 86400, 0
    for path in directory.glob("*.png"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                gone += 1
        except OSError:
            continue
    return gone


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
        image = _render(static_map, zoom=zoom, center=center)
        _draw_outlines(static_map, image, boundaries)
        return _png_image(image)
    except Exception:
        logger.exception("Outlook map render failed")
        return None


def stamp_test(png):
    """Stamp a red TEST MESSAGE ONLY banner across the top of a map image."""
    if not png:
        return png
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    banner_h = 54
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rectangle((0, 0, image.width, banner_h), fill=(200, 16, 16, 235))
    image.alpha_composite(overlay)
    draw = ImageDraw.Draw(image)
    font = _font(34)
    text = "TEST MESSAGE ONLY"
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    x = (image.width - (right - left)) // 2
    y = (banner_h - (bottom - top)) // 2 - top
    draw.text((x, y), text, font=font, fill="#FFFFFF", stroke_width=1, stroke_fill="#7A0000")
    return _png_image(image.convert("RGB"))
