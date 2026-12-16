"""Our APRS packet parser (FR-167, FR-172): APRS 1.0.1 and Mic-E, written for this project
(aprslib is GPLv2). Pure functions, no Django.

parse(line) -> Packet. It never raises: anything it can't make sense of comes back as
kind="invalid". Only the fields FR-172 keeps are returned; the packet's own timestamps, the
full path, direction-finding and range data, compression details and telemetry in comments
are read past and dropped.
"""

import math
import re
from dataclasses import dataclass, field

from . import symbols

KINDS = (
    "position",
    "mic_e",
    "object",
    "item",
    "status",
    "message",
    "bulletin",
    "weather",
    "telemetry",
    "nmea",
    "query",
    "capabilities",
    "third_party",
    "user_defined",
    "invalid",
    "other",
)
MICE_STATUS = {
    # (bit A, bit B, bit C) from the first three destination characters; 1 = "standard".
    (1, 1, 1): "Off Duty",
    (1, 1, 0): "En Route",
    (1, 0, 1): "In Service",
    (1, 0, 0): "Returning",
    (0, 1, 1): "Committed",
    (0, 1, 0): "Special",
    (0, 0, 1): "Priority",
    (0, 0, 0): "Emergency",
}
COMMENT_MAX = 200
RF_Q = {"qAR", "qAr", "qAo", "qAO"}


@dataclass
class Packet:
    source: str = ""
    dest: str = ""
    kind: str = "invalid"
    via_rf: bool = False
    igate: str = ""
    lat: float | None = None
    lon: float | None = None
    ambiguity: int = 0
    symbol_table: str = ""
    symbol_code: str = ""
    course: int | None = None
    speed_kt: float | None = None
    altitude_ft: int | None = None
    phg: str = ""
    comment: str = ""
    freq: str = ""
    tone: str = ""
    offset_khz: int | None = None
    mice_status: str = ""
    device: str = ""
    object_name: str = ""
    killed: bool = False
    addressee: str = ""
    text: str = ""
    msgno: str = ""
    weather: bool = False
    # Weather readings (FR-178): wind_dir, wind_mph, gust_mph, temp_f, rain_1h, rain_24h,
    # rain_midnight (inches), humidity (%), pressure_mb; only what was sent.
    wx: dict = field(default_factory=dict)
    # Telemetry (FR-178): {"seq", "values": [5 numbers or None], "bits": "01101001"} from T#
    # or base91 comment telemetry; telemetry_def: {"target", "parm"|"unit"|"eqns"|"bits": …}
    # from PARM. / UNIT. / EQNS. / BITS. messages.
    telemetry: dict = field(default_factory=dict)
    telemetry_def: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)

    @property
    def has_position(self):
        return self.lat is not None and self.lon is not None

    @property
    def station(self):
        """The callsign the position belongs to: an object's or item's name, else the sender."""
        return self.object_name or self.source


# ---------------------------------------------------------------------------- header


def _header(line):
    if ":" not in line or ">" not in line.split(":", 1)[0]:
        return None
    head, payload = line.split(":", 1)
    source, rest = head.split(">", 1)
    parts = rest.split(",")
    source = source.strip().upper()
    if not source or len(source) > 9 or not re.fullmatch(r"[A-Z0-9-]+", source):
        return None
    return source, parts[0].upper(), parts[1:], payload


def _origin(path):
    """(heard on RF, the iGate that heard it) from the path's q-construct."""
    for i, hop in enumerate(path):
        if hop.startswith("qA"):
            if hop in RF_Q:
                gate = path[i + 1] if i + 1 < len(path) else ""
                return True, gate.rstrip("*")
            return False, ""
    internet = any(h.rstrip("*").startswith(("TCPIP", "TCPXX")) for h in path)
    return not internet, ""


# -------------------------------------------------------------------------- positions


def _lat(text):
    """'4903.50N' (spaces allowed for ambiguity) -> (degrees, ambiguity)."""
    if len(text) != 8 or text[7] not in "NnSs" or text[4] != ".":
        raise ValueError(text)
    digits = text[:4] + text[5:7]
    ambiguity = digits.count(" ")
    digits = digits.replace(" ", "0")
    if not digits.isdigit():
        raise ValueError(text)
    deg, minutes = int(digits[:2]), int(digits[2:4]) + int(digits[4:6]) / 100
    value = deg + minutes / 60
    if value > 90 or minutes >= 60:
        raise ValueError(text)
    return (-value if text[7] in "Ss" else value), ambiguity


def _lon(text, ambiguity=0):
    if len(text) != 9 or text[8] not in "EeWw" or text[5] != ".":
        raise ValueError(text)
    digits = (text[:5] + text[6:8]).replace(" ", "0")
    if ambiguity:  # the latitude's ambiguity applies to the longitude too
        digits = digits[: 7 - ambiguity] + "0" * ambiguity
    if not digits.isdigit():
        raise ValueError(text)
    deg, minutes = int(digits[:3]), int(digits[3:5]) + int(digits[5:7]) / 100
    value = deg + minutes / 60
    if value > 180 or minutes >= 60:
        raise ValueError(text)
    return -value if text[8] in "Ww" else value


def _b91(text):
    value = 0
    for ch in text:
        n = ord(ch) - 33
        if not 0 <= n <= 90:
            raise ValueError(text)
        value = value * 91 + n
    return value


def _compressed(p, body):
    """13 characters: table, lat(4), lon(4), code, c, s, type. Returns what's left."""
    if len(body) < 13:
        raise ValueError(body)
    p.symbol_table = body[0]
    p.lat = round(90 - _b91(body[1:5]) / 380926, 6)
    p.lon = round(-180 + _b91(body[5:9]) / 190463, 6)
    p.symbol_code = body[9]
    c, s, t = body[10], body[11], body[12]
    if c != " ":
        ctype = (ord(t) - 33) >> 3 & 3 if "!" <= t <= "{" else 0
        if ctype == 2:  # GGA source: c/s is altitude
            p.altitude_ft = round(1.002 ** _b91(c + s))
        elif "!" <= c <= "z":
            p.course = (ord(c) - 33) * 4 or None
            p.speed_kt = round(1.08 ** (ord(s) - 33) - 1, 1)
        # "{" = radio range: dropped
    if not (-90 <= p.lat <= 90 and -180 <= p.lon <= 180):
        raise ValueError(body)
    return body[13:]


def _uncompressed(p, body):
    """'4903.50N/07201.75W>' then an optional 7-character data extension. Returns the rest."""
    p.lat, p.ambiguity = _lat(body[:8])
    p.symbol_table = body[8]
    p.lon = _lon(body[9:18], p.ambiguity)
    p.symbol_code = body[18]
    p.lat, p.lon = round(p.lat, 6), round(p.lon, 6)
    rest = body[19:]
    ext = rest[:7]
    if re.fullmatch(r"\d{3}/\d{3}", ext) and p.symbol_code != "_":
        course, speed = int(ext[:3]), int(ext[4:])
        p.course = course if 0 < course <= 360 else None
        p.speed_kt = float(speed)
        rest = rest[7:]
        if re.match(r"/\d{3}/\d{3}", rest):  # DF bearing/NRQ: dropped
            rest = rest[8:]
    elif ext.startswith("PHG") and len(ext) == 7:
        p.phg = ext[3:]
        rest = rest[7:]
    elif ext.startswith(("RNG", "DFS")) and len(ext) == 7:
        rest = rest[7:]  # range / DF signal strength: dropped
    return rest


def _position(p, body):
    if not body:
        raise ValueError("empty")
    if body[0] in "/\\ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij":
        rest = _compressed(p, body)
    else:
        rest = _uncompressed(p, body)
    if p.symbol_code == "_" and re.match(r"(\d{3}|\.{3}| {3})/(\d{3}|\.{3}| {3})", rest):
        p.weather = True  # wind direction/speed then g t r p P h b ...
        _wx_set(p.wx, "c", _wx_int(rest[:3]), set())
        _wx_set(p.wx, "s", _wx_int(rest[4:7]), set())
        return _wx_fields(rest[7:], p.wx, {"c", "s"})
    if p.symbol_code == "_" and WX_START.match(rest):
        # Compressed weather: its course/speed bytes are the wind (speed in knots).
        p.weather = True
        if p.course is not None:
            p.wx["wind_dir"] = p.course % 360
        if p.speed_kt is not None:
            p.wx["wind_mph"] = round(p.speed_kt * 1.15078, 1)
        p.course = p.speed_kt = None
        return _wx_fields(rest, p.wx, {"c", "s"})
    return rest


# ---------------------------------------------------------------------------- weather

# APRS 1.0.1 weather fields: letter -> width. c wind direction, s wind speed (mph; a second
# "s" is snowfall), g gust (mph), t temperature (°F), r / p / P rain in the last hour / 24
# hours / since midnight (hundredths of an inch), h humidity (00 = 100%), b pressure (tenths
# of a millibar); L / l luminosity and # the raw rain counter are read past and dropped.
WX_WIDTH = {"c": 3, "s": 3, "g": 3, "t": 3, "r": 3, "p": 3, "P": 3, "h": 2, "b": 5,
            "L": 3, "l": 3, "#": 3}  # fmt: skip
WX_START = re.compile(r"[cgtrpPhb](-?\d+|\.+| +)")


def _wx_int(raw):
    raw = raw.strip()
    return int(raw) if re.fullmatch(r"-?\d+", raw) else None


def _wx_set(wx, key, value, seen):
    if value is None:
        return
    if key == "c" and 0 <= value <= 360:
        wx["wind_dir"] = value % 360
    elif key == "s" and "s" not in seen and 0 <= value < 300:
        wx["wind_mph"] = value
    elif key == "g" and 0 <= value < 300:
        wx["gust_mph"] = value
    elif key == "t" and -100 <= value <= 150:
        wx["temp_f"] = value
    elif key in ("r", "p", "P") and 0 <= value < 2000:
        wx[{"r": "rain_1h", "p": "rain_24h", "P": "rain_midnight"}[key]] = value / 100
    elif key == "h" and 0 <= value <= 100:
        wx["humidity"] = value or 100
    elif key == "b" and 8000 <= value <= 11000:
        wx["pressure_mb"] = value / 10


def _wx_fields(text, wx, seen):
    """Read weather fields from the start of `text` into `wx`; returns what's after them."""
    i = 0
    seen = set(seen)
    while i < len(text):
        key = text[i]
        width = WX_WIDTH.get(key)
        raw = text[i + 1 : i + 1 + width] if width else ""
        if not width or len(raw) < width or not re.fullmatch(r"-?\d+|[. ]+", raw):
            break
        _wx_set(wx, key, _wx_int(raw), seen)
        seen.add(key)
        i += 1 + width
    return text[i:].strip()


# --------------------------------------------------------------------------- telemetry

TELEMETRY_DEF = ("PARM.", "UNIT.", "EQNS.", "BITS.")


def _number(text):
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _telemetry(body):
    """'#005,199,000,255,073,123,01101001' -> {"seq", "values", "bits"}."""
    if not body.startswith("#"):
        return {}
    parts = body[1:].split(",")
    if len(parts) < 2:
        return {}
    values = [_number(v.strip()) for v in parts[1:6]]
    values += [None] * (5 - len(values))
    bits = parts[6].strip()[:8] if len(parts) > 6 else ""
    return {"seq": parts[0].strip()[:5], "values": values,
            "bits": bits if re.fullmatch(r"[01]{1,8}", bits) else ""}  # fmt: skip


def _comment_telemetry(text):
    """Base91 comment telemetry |ssAABBCCDDEEFF| -> {"seq", "values", "bits"}."""
    m = TELEMETRY_IN_COMMENT.search(text)
    if not m:
        return {}
    inner = m.group(0)[1:-1]
    if len(inner) % 2 or not 4 <= len(inner) <= 16:
        return {}
    pairs = [_b91(inner[i : i + 2]) for i in range(0, len(inner), 2)]
    values = pairs[1:6]
    bits = format(pairs[6], "08b")[::-1] if len(pairs) > 6 and pairs[6] < 256 else ""
    return {"seq": str(pairs[0]), "values": values + [None] * (5 - len(values)), "bits": bits}


def _telemetry_def(target, text):
    """PARM. / UNIT. / EQNS. / BITS. message text -> {"target", <kind>: …}."""
    kind, rest = text[:4].lower(), text[5:]
    out = {"target": target}
    if kind in ("parm", "unit"):
        out[kind] = [x.strip()[:20] for x in rest.split(",")][:13]
    elif kind == "eqns":
        nums = [_number(x.strip()) for x in rest.split(",")][:15]
        if len(nums) < 15 or None in nums:
            return {}
        out["eqns"] = [nums[i : i + 3] for i in range(0, 15, 3)]
    elif kind == "bits":
        sense, _, title = rest.partition(",")
        if not re.fullmatch(r"[01]{8}", sense.strip()):
            return {}
        out["bits"] = sense.strip()
        out["title"] = title.strip()[:40]
    return out


# ----------------------------------------------------------------------------- Mic-E


def _mice_digit(ch):
    """Destination character -> (digit or None for ambiguity, message bit, standard?)."""
    if "0" <= ch <= "9":
        return int(ch), 0, None
    if "A" <= ch <= "J":
        return ord(ch) - 65, 1, False
    if ch == "K":
        return None, 1, False
    if ch == "L":
        return None, 0, None
    if "P" <= ch <= "Y":
        return ord(ch) - 80, 1, True
    if ch == "Z":
        return None, 1, True
    raise ValueError(ch)


def _mice(p, dest, info):
    dest = dest.split("-")[0]
    if len(dest) != 6 or len(info) < 8:
        raise ValueError("mic-e")
    decoded = [_mice_digit(c) for c in dest]
    digits = ["0" if d is None else str(d) for d, _, _ in decoded]
    p.ambiguity = sum(1 for d, _, _ in decoded if d is None)
    deg, minutes = int("".join(digits[:2])), int("".join(digits[2:4]))
    hundredths = int("".join(digits[4:6]))
    lat = deg + (minutes + hundredths / 100) / 60
    north = "P" <= dest[3] <= "Z"
    offset = 100 if "P" <= dest[4] <= "Z" else 0
    west = "P" <= dest[5] <= "Z"

    bits = tuple(b for _, b, _ in decoded[:3])
    kinds = {s for _, b, s in decoded[:3] if b}
    if bits == (0, 0, 0):
        p.mice_status = "Emergency"
    elif kinds == {True}:
        p.mice_status = MICE_STATUS[bits]
    elif kinds == {False}:
        p.mice_status = f"Custom {7 - (bits[0] * 4 + bits[1] * 2 + bits[2])}"
    else:
        p.mice_status = "Unknown"

    d = ord(info[0]) - 28 + offset
    if 180 <= d <= 189:
        d -= 80
    elif 190 <= d <= 199:
        d -= 190
    m = ord(info[1]) - 28
    if m >= 60:
        m -= 60
    h = ord(info[2]) - 28
    lon = d + (m + h / 100) / 60
    if not (0 <= lat <= 90 and 0 <= lon <= 180 and 0 <= m < 60 and 0 <= h < 100):
        raise ValueError("mic-e range")
    p.lat = round(lat if north else -lat, 6)
    p.lon = round(-lon if west else lon, 6)

    sp, dc, se = ord(info[3]) - 28, ord(info[4]) - 28, ord(info[5]) - 28
    speed = sp * 10 + dc // 10
    course = (dc % 10) * 100 + se
    if speed >= 800:
        speed -= 800
    if course >= 400:
        course -= 400
    p.speed_kt = float(speed)
    p.course = course if 0 < course <= 360 else None
    p.symbol_code, p.symbol_table = info[6], info[7]

    rest = info[8:]
    device = ""
    if rest[:1] in (">", "]"):
        last = rest[-1:] if rest[-1:] in "=^&" else ""
        device = symbols.MICE_KENWOOD.get((rest[0], last), "")
        rest = rest[1 : -1 if last else None]
    elif rest[:1] in ("`", "'"):
        rest = rest[1:]
        tail = rest[-2:]
        if tail in symbols.MICE_SUFFIX:
            device = symbols.MICE_SUFFIX[tail]
            rest = rest[:-2]
    alt = re.match(r"(.{3})\}", rest)
    if alt:
        try:
            p.altitude_ft = round((_b91(alt.group(1)) - 10000) * 3.28084)
            rest = rest[4:]
        except ValueError:
            pass
    p.device = device
    return rest


# -------------------------------------------------------------------- comment fields

FREQ = re.compile(r"(?<![\d.])(\d{2,4}\.\d{2,4})\s?MHz\b", re.I)
TONE = re.compile(r"(?<![A-Za-z0-9])([TtCD])(\d{3})(?![\d.])")
TOFF = re.compile(r"(?<![A-Za-z0-9])Toff\b", re.I)
OFFSET = re.compile(r"(?<![\w.])([+-])(\d{3})(?![\d.])")
ALT = re.compile(r"/A=(-?\d{5,6})")
TELEMETRY_IN_COMMENT = re.compile(r"\|[!-{]{2,}\|")
DAO = re.compile(r"![A-Za-z\"'][!-{]{2}!")


def _comment(p, text):
    alt = ALT.search(text)
    if alt:
        p.altitude_ft = int(alt.group(1))
        text = text[: alt.start()] + text[alt.end() :]
    if not p.telemetry:
        try:
            p.telemetry = _comment_telemetry(text)
        except ValueError:
            p.telemetry = {}
    text = TELEMETRY_IN_COMMENT.sub("", text)
    text = DAO.sub("", text)
    freq = FREQ.search(text)
    if freq:
        p.freq = freq.group(1)
        text = text[: freq.start()] + text[freq.end() :]
        tone = TONE.search(text)
        if tone:
            p.tone = tone.group(1).upper() + tone.group(2)
            text = text[: tone.start()] + text[tone.end() :]
        elif TOFF.search(text):
            p.tone = "off"
            text = TOFF.sub("", text, count=1)
        offset = OFFSET.search(text)
        if offset:
            p.offset_khz = int(offset.group(2)) * 10 * (-1 if offset.group(1) == "-" else 1)
            text = text[: offset.start()] + text[offset.end() :]
    text = " ".join(text.split())
    p.comment = text[:COMMENT_MAX]


# ---------------------------------------------------------------------------- NMEA


def _nmea(p, body):
    fields = body.split("*")[0].split(",")
    kind = fields[0][3:] if len(fields[0]) == 6 else ""
    if kind == "RMC" and len(fields) >= 7 and fields[2] == "A":
        lat, ns, lon, ew = fields[3], fields[4], fields[5], fields[6]
    elif kind == "GGA" and len(fields) >= 7 and fields[6] not in ("", "0"):
        lat, ns, lon, ew = fields[2], fields[3], fields[4], fields[5]
    else:
        return
    try:
        la = int(lat[:2]) + float(lat[2:]) / 60
        lo = int(lon[:3]) + float(lon[3:]) / 60
    except ValueError:
        return
    p.lat = round(-la if ns == "S" else la, 6)
    p.lon = round(-lo if ew == "W" else lo, 6)
    if kind == "RMC" and len(fields) >= 9:
        try:
            p.speed_kt = float(fields[7] or 0)
            course = float(fields[8] or 0)
            p.course = round(course) if course else None
        except ValueError:
            pass
    p.symbol_table, p.symbol_code = "/", "/"


# ------------------------------------------------------------------------------ main


def _body(p, dest, payload, depth=0):
    if not payload:
        p.kind = "invalid"
        return
    dti, body = payload[0], payload[1:]
    if dti in "!=":
        p.kind = "position"
        _comment(p, _position(p, body))
    elif dti in "/@":
        p.kind = "position"
        _comment(p, _position(p, body[7:]))  # the timestamp is dropped
    elif dti in "`'\x1c\x1d":
        p.kind = "mic_e"
        _comment(p, _mice(p, dest, body))
    elif dti == ";":
        if len(body) < 18 or body[9] not in "*_":
            raise ValueError("object")
        p.kind = "object"
        p.object_name = body[:9].strip()
        p.killed = body[9] == "_"
        _comment(p, _position(p, body[17:]))
    elif dti == ")":
        m = re.match(r"([^!_]{3,9})([!_])", body)
        if not m:
            raise ValueError("item")
        p.kind = "item"
        p.object_name = m.group(1).strip()
        p.killed = m.group(2) == "_"
        _comment(p, _position(p, body[m.end() :]))
    elif dti == ">":
        p.kind = "status"
        text = body[7:] if re.match(r"\d{6}z", body) else body
        p.text = " ".join(text.split())[:COMMENT_MAX]
    elif dti == ":":
        if len(body) < 10 or body[9] != ":":
            raise ValueError("message")
        p.addressee = body[:9].strip().upper()
        text = body[10:]
        if "{" in text:
            text, p.msgno = text.rsplit("{", 1)
            p.msgno = p.msgno[:5]
        p.text = text[:COMMENT_MAX]
        if text.startswith(TELEMETRY_DEF):
            p.kind = "telemetry"
            p.telemetry_def = _telemetry_def(p.addressee, text.rstrip())
        elif p.addressee.startswith("BLN") or p.addressee.startswith(("NWS-", "NWS_")):
            p.kind = "bulletin"
        else:
            p.kind = "message"
    elif dti == "_":
        p.kind = "weather"
        p.weather = True
        if re.match(r"\d{8}", body):  # positionless: a timestamp, then c s g t r p P h b
            _wx_fields(body[8:], p.wx, set())
    elif dti in "#*":
        p.kind = "weather"  # Peet Bros weather stations
        p.weather = True
    elif dti == "T":
        p.kind = "telemetry"
        p.telemetry = _telemetry(body)
    elif dti == "$":
        p.kind = "nmea"
        _nmea(p, payload)
    elif dti == "?":
        p.kind = "query"
    elif dti == "<":
        p.kind = "capabilities"
    elif dti == "{":
        p.kind = "user_defined"
    elif dti == "}" and depth == 0:
        inner = _header(body)
        if not inner:
            raise ValueError("third party")
        source, inner_dest, inner_path, inner_payload = inner
        p.source, p.dest = source, inner_dest
        if any(h.rstrip("*").startswith(("TCPIP", "TCPXX")) for h in inner_path):
            p.via_rf, p.igate = False, ""
        _body(p, inner_dest, inner_payload, depth + 1)
        p.extra["third_party"] = True
    elif dti == "[":
        p.kind = "status"  # Maidenhead beacon (obsolete)
        p.text = body[:COMMENT_MAX]
    else:
        # Some TNCs put text before the position: "!" anywhere in the first 40 characters.
        at = payload.find("!", 0, 41)
        if at > 0:
            p.kind = "position"
            _comment(p, _position(p, payload[at + 1 :]))
        else:
            p.kind = "other"


def parse(line):
    """One APRS-IS line -> Packet (kind "invalid" if it can't be read)."""
    line = line.rstrip("\r\n")
    header = _header(line)
    if header is None:
        return Packet(kind="invalid")
    source, dest, path, payload = header
    via_rf, igate = _origin(path)
    p = Packet(source=source, dest=dest, via_rf=via_rf, igate=igate)
    try:
        _body(p, dest, payload)
    except (ValueError, IndexError):
        return Packet(source=p.source, dest=dest, kind="invalid", via_rf=via_rf, igate=igate)
    if p.lat is not None and (math.isnan(p.lat) or math.isnan(p.lon)):
        p.lat = p.lon = None
    if p.kind not in ("mic_e",) and not p.device:
        p.device = symbols.tocall_device(p.dest)
    if p.weather and p.kind in ("position", "object", "item"):
        p.kind = "weather"
    return p
