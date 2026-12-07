"""Parse GRLevelX placefiles (grlevelx.com/manuals/gis/files_places.htm, "version 1.2", the
format GR2Analyst 3 reads) into plain JSON-able items for the map and Slack.

Tolerant like the GR programs: a line that can't be understood is skipped and counted,
never fatal. Settings (Color, Threshold, TimeRange) carry forward to the items after them.
Besides the documented statements, `Title:` and `TimeRange: start end` (de-facto
extensions used by e.g. Spotter Network and IEM feeds) and the old `Place:` are read.

Item shapes (all coordinates [lat, lon]; colours [r, g, b, a]):
- line:      points, color, width, hover
- polygon:   contours [[points], ...] (odd winding), color (first point's), colors per point
- triangles: points (3 per triangle), colors per point
- image:     file, points, tex [[u, v], ...]
- icon:      at, angle, file (IconFile number), icon (1-based cell), hover
- text:      at, font, text, hover
- place:     at, text
plus, on every item: threshold (nautical miles, 999 = always), time [start, end] or None,
and for items inside an Object block: object [lat, lon] with the item's own coordinates
being pixel offsets (x right, y up) from it.
"""

import re
from datetime import datetime

MAX_ITEMS = 50_000
MAX_BYTES = 10 * 1024 * 1024  # default; Config → Polling → Placefiles sets the real limit
MAX_LINE_POINTS = 10_000
DEFAULT_THRESHOLD = 999.0
WHITE = [255, 255, 255, 255]

_STATEMENT = re.compile(r"^\s*([A-Za-z]+)\s*:\s*(.*)$")
_END = re.compile(r"^\s*End\s*:?\s*$", re.IGNORECASE)


class PlacefileError(ValueError):
    pass


def _fields(text):
    """Comma-separated fields; "quoted strings" keep their commas."""
    out, buf, quoted, was_quoted = [], [], False, False
    for ch in text:
        if ch == '"':
            quoted = not quoted
            was_quoted = True
            continue
        if ch == "," and not quoted:
            value = "".join(buf)
            out.append(value if was_quoted else value.strip())
            buf, was_quoted = [], False
            continue
        buf.append(ch)
    value = "".join(buf)
    out.append(value if was_quoted else value.strip())
    return out


def _hover(value):
    return (value or "").replace("\\n", "\n").strip()


def _num(value):
    return float(str(value).strip())


def _color(values, default=None):
    """[r, g, b, a] from 3 or 4 numbers (0-255), else default."""
    try:
        parts = [int(round(_num(v))) for v in values[:4]]
    except (TypeError, ValueError):
        return default
    if len(parts) < 3:
        return default
    if len(parts) == 3:
        parts.append(255)
    return [max(0, min(255, p)) for p in parts]


def _latlon(a, b):
    lat, lon = _num(a), _num(b)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("off the map")
    return [round(lat, 6), round(lon, 6)]


def _time(value):
    value = value.strip()
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()


class _State:
    def __init__(self):
        self.color = list(WHITE)
        self.threshold = DEFAULT_THRESHOLD
        self.time = None


def parse(text, max_bytes=None):
    """The placefile as {"title", "refresh", "items", "fonts", "iconfiles", "assets",
    "skipped", "truncated"}."""
    limit = max_bytes or MAX_BYTES
    too_big = f"The placefile is larger than {limit // (1024 * 1024)} MB."
    if isinstance(text, bytes):
        if len(text) > limit:
            raise PlacefileError(too_big)
        text = text.decode("utf-8", errors="replace")
    elif len(text.encode("utf-8", errors="replace")) > limit:
        raise PlacefileError(too_big)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    state = _State()
    out = {
        "title": "",
        "refresh": None,
        "items": [],
        "fonts": {},
        "iconfiles": {},
        "assets": [],
        "skipped": 0,
        "truncated": False,
    }
    items = out["items"]
    block = None  # the open Line/Polygon/Triangles/Image block
    obj = None  # [lat, lon] of the open Object

    def add(item):
        if len(items) >= MAX_ITEMS:
            out["truncated"] = True
            return
        item["threshold"] = state.threshold
        item["time"] = state.time
        if obj is not None:
            item["object"] = obj
        items.append(item)

    def asset(name):
        name = name.strip()
        if name and name not in out["assets"]:
            out["assets"].append(name)

    def point(fields, offsets):
        if offsets:
            return [round(_num(fields[0]), 2), round(_num(fields[1]), 2)]
        return _latlon(fields[0], fields[1])

    def close_block():
        nonlocal block
        kind = block["type"]
        if kind == "line" and len(block["points"]) >= 2:
            add(block)
        elif kind == "polygon":
            contours = [c for c in block.pop("open") if len(c) >= 3]
            if contours:
                block["contours"] = contours
                block["color"] = block["colors"][0] if block["colors"] else state.color
                add(block)
        elif kind == "triangles":
            usable = len(block["points"]) // 3 * 3
            if usable:
                block["points"] = block["points"][:usable]
                block["colors"] = block["colors"][:usable]
                add(block)
        elif kind == "image" and len(block["points"]) >= 3:
            add(block)
        block = None

    for raw in lines:
        if out["truncated"]:
            break
        line = raw.strip()
        if not line or line.startswith(";") or line.startswith("//"):
            continue
        if _END.match(line):
            if block is not None:
                close_block()
            elif obj is not None:
                obj = None
            continue
        try:
            if block is not None:
                found = _STATEMENT.match(line)
                if found and not re.match(r"^\s*-?\d", line):
                    # A new statement without End: close what was open, then read it.
                    close_block()
                else:
                    fields = _fields(line)
                    offsets = obj is not None
                    if block["type"] == "line":
                        if len(block["points"]) < MAX_LINE_POINTS:
                            block["points"].append(point(fields, offsets))
                    elif block["type"] == "polygon":
                        p = point(fields, offsets)
                        contour = block["open"][-1]
                        block["colors"].append(_color(fields[2:6], state.color))
                        # A repeated first point closes this contour; the next starts anew.
                        if contour and p == contour[0] and len(contour) >= 3:
                            contour.append(p)
                            block["open"].append([])
                        else:
                            contour.append(p)
                    elif block["type"] == "triangles":
                        block["points"].append(point(fields, offsets))
                        block["colors"].append(_color(fields[2:6], state.color))
                    elif block["type"] == "image":
                        block["points"].append(point(fields, offsets))
                        u = _num(fields[2])
                        v = _num(fields[3]) if len(fields) > 3 and fields[3] else 0.0
                        block["tex"].append([u, v])
                    continue
            found = _STATEMENT.match(line)
            if not found:
                out["skipped"] += 1
                continue
            keyword, rest = found[1].lower(), found[2]
            fields = _fields(rest)
            if keyword == "title":
                out["title"] = rest.strip()[:200]
            elif keyword == "refresh":
                out["refresh"] = int(_num(fields[0]) * 60)
            elif keyword == "refreshseconds":
                out["refresh"] = int(_num(fields[0]))
            elif keyword == "threshold":
                state.threshold = _num(fields[0])
            elif keyword == "color":
                parts = rest.replace(",", " ").split()
                state.color = _color(parts, state.color)
            elif keyword == "timerange":
                parts = rest.split()
                state.time = [_time(parts[0]), _time(parts[1])] if len(parts) >= 2 else None
            elif keyword == "iconfile":
                number = int(_num(fields[0]))
                file_name = ",".join(fields[5:]).strip()
                out["iconfiles"][str(number)] = {
                    "w": int(_num(fields[1])),
                    "h": int(_num(fields[2])),
                    "hx": int(_num(fields[3])),
                    "hy": int(_num(fields[4])),
                    "file": file_name,
                }
                asset(file_name)
            elif keyword == "font":
                number = int(_num(fields[0]))
                flags = int(_num(fields[2])) if len(fields) > 2 and fields[2] else 0
                out["fonts"][str(number)] = {
                    "px": max(6, min(72, int(_num(fields[1])))),
                    "bold": bool(flags & 1),
                    "italic": bool(flags & 2),
                    "face": (fields[3] if len(fields) > 3 else "").strip()[:60],
                }
            elif keyword == "icon":
                offsets = obj is not None
                add(
                    {
                        "type": "icon",
                        "at": point(fields, offsets),
                        "angle": _num(fields[2]) if fields[2] else 0.0,
                        "file": int(_num(fields[3])),
                        "icon": int(_num(fields[4])),
                        "hover": _hover(fields[5]) if len(fields) > 5 else "",
                        "color": state.color,
                    }
                )
            elif keyword == "text":
                offsets = obj is not None
                add(
                    {
                        "type": "text",
                        "at": point(fields, offsets),
                        "font": int(_num(fields[2])) if fields[2] else 1,
                        "text": _hover(fields[3]) if len(fields) > 3 else "",
                        "hover": _hover(fields[4]) if len(fields) > 4 else "",
                        "color": state.color,
                    }
                )
            elif keyword == "place":
                add(
                    {
                        "type": "place",
                        "at": _latlon(fields[0], fields[1]),
                        "text": ",".join(fields[2:]).strip(),
                        "color": state.color,
                    }
                )
            elif keyword == "object":
                obj = _latlon(fields[0], fields[1])
            elif keyword == "line":
                block = {
                    "type": "line",
                    "width": max(1, min(20, int(_num(fields[0])))) if fields[0] else 1,
                    "hover": _hover(fields[2]) if len(fields) > 2 else "",
                    "color": state.color,
                    "points": [],
                }
            elif keyword == "polygon":
                block = {"type": "polygon", "open": [[]], "colors": [], "hover": ""}
            elif keyword == "triangles":
                block = {"type": "triangles", "points": [], "colors": []}
            elif keyword == "image":
                file_name = rest.strip()
                asset(file_name)
                block = {"type": "image", "file": file_name, "points": [], "tex": []}
            else:
                out["skipped"] += 1
        except (ValueError, IndexError, TypeError, ZeroDivisionError):
            out["skipped"] += 1
    if block is not None:
        close_block()
    return out


def _when(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def current_items(items, now):
    """The items to show at `now`. Untimed items always; timed ones (TimeRange) if their
    range holds now, plus every item of the latest frame that has started, even if its
    range has already closed: a loop such as CIMSS ProbSevere is a few minutes behind real
    time, and its newest frame is what GR programs show with live radar. Frames that start
    in the future are left out. Returns (items, latest frame start or None)."""
    latest = None
    for item in items:
        start = _when((item.get("time") or [None])[0])
        if start is not None and start <= now and (latest is None or start > latest):
            latest = start
    if latest is None and not any(item.get("time") for item in items):
        return items, None
    shown = []
    for item in items:
        span = item.get("time")
        if not span:
            shown.append(item)
            continue
        start, end = _when(span[0]), _when(span[1])
        if start is not None and start == latest:
            shown.append(item)
        elif (start is None or start <= now) and (end is None or end >= now):
            shown.append(item)
    return shown, latest
