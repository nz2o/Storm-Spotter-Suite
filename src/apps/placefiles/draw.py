"""Draw placefiles onto a Slack map image (apps.slack.maps.render_alert_png), for the
site-wide placefiles an administrator marked "on Slack maps".

Lines, polygons, triangles, icons, text and places are drawn; Image: textures are not.
Thresholds are checked against the map's own extent, TimeRange against the render time.
"""

import io
import logging
from datetime import datetime

from django.utils import timezone
from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)
NM_PER_DEGREE_LAT = 60.0


def slack_placefiles():
    from .models import Placefile

    return list(
        Placefile.objects.filter(owner__isnull=True, is_enabled=True, on_slack=True)
        .prefetch_related("assets")
        .order_by("sort", "name")
    )


def _in_time(item, now):
    span = item.get("time")
    if not span:
        return True
    start, end = span
    try:
        if start and datetime.fromisoformat(start) > now:
            return False
        if end and datetime.fromisoformat(end) < now:
            return False
    except (TypeError, ValueError):
        return True
    return True


def _rgba(c):
    c = list(c or [255, 255, 255, 255]) + [255]
    return tuple(int(v) for v in c[:4])


def _icon(sheets, spec, number, angle):
    sheet = sheets.get(spec["file"])
    if sheet is None or number < 1:
        return None
    columns = max(1, sheet.width // spec["w"])
    i = number - 1
    x, y = (i % columns) * spec["w"], (i // columns) * spec["h"]
    if y + spec["h"] > sheet.height:
        return None
    icon = sheet.crop((x, y, x + spec["w"], y + spec["h"]))
    if angle:
        icon = icon.rotate(
            -angle, resample=Image.BICUBIC, expand=False, center=(spec["hx"], spec["hy"])
        )
    return icon


def draw(static_map, image, placefiles, now=None):
    """Draw onto image (RGBA, in place). Returns the names of the placefiles drawn."""
    from apps.alerts.radar import _static_box
    from apps.slack.maps import _font, _px

    now = now or timezone.now()
    south, _west, north, _east = _static_box(static_map)
    visible_nm = (north - south) * NM_PER_DEGREE_LAT
    drawn = []
    for placefile in placefiles:
        parsed = placefile.parsed or {}
        sheets = {}
        for asset in placefile.assets.all():
            try:
                sheets[asset.name] = Image.open(io.BytesIO(bytes(asset.data))).convert("RGBA")
            except Exception:  # noqa: BLE001
                logger.debug("Placefile asset %s unreadable", asset.name, exc_info=True)
        layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        pen = ImageDraw.Draw(layer)
        count = 0
        for item in parsed.get("items", []):
            if item.get("threshold") is not None and visible_nm > item["threshold"]:
                continue
            if not _in_time(item, now):
                continue
            try:
                count += _draw_item(static_map, layer, pen, parsed, sheets, item, _px, _font)
            except Exception:  # noqa: BLE001  one bad item doesn't spoil the map
                logger.debug("Placefile item skipped", exc_info=True)
        if count:
            image.alpha_composite(layer)
            drawn.append(placefile.name)
    return drawn


def _draw_item(static_map, layer, pen, parsed, sheets, item, px, font):
    obj = item.get("object")
    w, h = layer.size

    def at(point):
        if obj:
            x, y = px(static_map, obj[1], obj[0])
            return x + point[0], y - point[1]
        return px(static_map, point[1], point[0])

    def on_map(xy, margin=50):
        return -margin <= xy[0] <= w + margin and -margin <= xy[1] <= h + margin

    kind = item.get("type")
    if kind == "line":
        points = [at(p) for p in item["points"]]
        if not any(on_map(p, 400) for p in points):
            return 0
        pen.line(
            points, fill=_rgba(item.get("color")), width=int(item.get("width", 1)), joint="curve"
        )
        return 1
    if kind == "polygon":
        fill = _rgba(item.get("color"))
        for contour in item["contours"]:
            pen.polygon([at(p) for p in contour], fill=fill)
        return 1
    if kind == "triangles":
        points, colors = item["points"], item.get("colors") or []
        for i in range(0, len(points) - 2, 3):
            cs = [_rgba(colors[i + k] if i + k < len(colors) else None) for k in range(3)]
            avg = tuple(sum(c[j] for c in cs) // 3 for j in range(4))
            pen.polygon([at(p) for p in points[i : i + 3]], fill=avg)
        return 1
    if kind == "icon":
        spec = (parsed.get("iconfiles") or {}).get(str(item["file"]))
        if not spec:
            return 0
        x, y = at(item["at"])
        if not on_map((x, y)):
            return 0
        icon = _icon(sheets, spec, int(item["icon"]), float(item.get("angle") or 0))
        if icon is None:
            return 0
        layer.alpha_composite(icon, (int(x - spec["hx"]), int(y - spec["hy"])))
        return 1
    if kind in ("text", "place"):
        x, y = at(item["at"])
        if not on_map((x, y)) or not item.get("text"):
            return 0
        spec = (parsed.get("fonts") or {}).get(str(item.get("font", 1))) or {"px": 12}
        face = font(int(spec.get("px", 12)))
        color = _rgba(item.get("color"))
        if kind == "place":
            pen.ellipse((x - 3, y - 3, x + 3, y + 3), fill=color, outline=(0, 0, 0, 255))
        pen.text(
            (x, y), item["text"], font=face, fill=color, anchor="mm",
            stroke_width=2, stroke_fill=(0, 0, 0, 220),
        )  # fmt: skip
        return 1
    return 0
