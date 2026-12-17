"""Radar colour tables (FR-89): built-in ones, and GR2Analyst-format palettes an admin adds.

Only radar this site draws itself can be recoloured: Level II sweeps (reflectivity,
velocity, correlation coefficient, ZDR) and the Level III correlation coefficient and ZDR
images. Tiles from the Iowa Environmental Mesonet and NOAA's GeoServer come already
coloured by their source.

Each map moment has built-in tables and any number of admin palettes. Config → Map →
Radar colours sets the site default per moment; each person can pick another on the map.

GR2Analyst palette format (the .pal files spotters already share), the parts used here:

    Product: BV            BR reflectivity, BV/SRV velocity, CC, ZDR
    Units: KTS             KTS/MPH on velocity converts from m/s unless Scale: is given
    Scale: 1.943844        data × Scale + Offset = the values in the Color lines
    Offset: 0
    Color: 10 0 255 0              blends to the next entry's colour
    Color: 10 0 255 0 0 128 0      blends from the first colour to the second
    Color4: 10 0 255 0 255 ...     the same with alpha
    SolidColor: 10 0 255 0         one colour up to the next entry
    SolidColor4: 10 0 255 0 255
    RF: 119 0 125                  range folded (ignored: not in the decoded data)

Values under the first entry are left clear; over the last, the last colour.
"""

import hashlib
import re

import numpy as np

from apps.core.models import SiteSetting

from . import level3

KEY = "map.radar_palettes"
MOMENTS = {
    "REF": "Reflectivity",
    "VEL": "Velocity",
    "RHO": "Correlation coefficient",
    "ZDR": "Differential reflectivity (ZDR)",
}
# The map's radar products that this site may draw itself, and their moment.
PRODUCT_MOMENTS = {"N0B": "REF", "N0U": "VEL", "N0S": "VEL", "N0C": "RHO", "N0X": "ZDR"}
GR_PRODUCTS = {"BR": "REF", "BV": "VEL", "SRV": "VEL", "CC": "RHO", "ZDR": "ZDR"}
MAX_TEXT = 20000
MAX_ENTRIES = 512
UNIT_SCALES = {"KTS": 1.943844, "KT": 1.943844, "KNOTS": 1.943844, "MPH": 2.236936}
UNIT_LABELS = {"REF": "dBZ", "VEL": "kt", "RHO": "", "ZDR": "dB"}


class PaletteError(ValueError):
    """A palette that can't be used; the message is shown in Config."""


class Palette:
    def __init__(self, pid, name, moment, colormap, scale, builtin=False, version=""):
        self.id, self.name, self.moment = pid, name, moment
        self._colormap, self._scale = colormap, scale
        self.builtin, self.version = builtin, version

    def colormap(self, values):
        return self._colormap(values)

    def scale(self):
        return self._scale()


BUILTIN = {
    "REF": [
        Palette(
            "nws",
            "NWS (radar.weather.gov)",
            "REF",
            level3.ref_colormap,
            level3.ref_scale,
            True,
        )
    ],
    "VEL": [Palette("classic", "Classic", "VEL", level3.vel_colormap, level3.vel_scale, True)],
    "RHO": [Palette("classic", "Classic", "RHO", level3.cc_colormap, level3.cc_scale, True)],
    "ZDR": [Palette("classic", "Classic", "ZDR", level3.zdr_colormap, level3.zdr_scale, True)],
}


# --- GR2Analyst palettes ---------------------------------------------------------------

_NUM = r"[-+]?\d+(?:\.\d+)?"


def _ints(parts, n, line_no):
    try:
        values = [int(round(float(p))) for p in parts[:n]]
    except ValueError as exc:
        raise PaletteError(f"Line {line_no}: colour values must be numbers.") from exc
    if any(v < 0 or v > 255 for v in values):
        raise PaletteError(f"Line {line_no}: colour values go from 0 to 255.")
    return values


def parse(text, moment=None):
    """{"moment", "entries": [(value, (r,g,b,a), (r,g,b,a) or None, solid)], "scale",
    "offset", "units"} from a GR2Analyst palette. moment: used when the file has no
    Product line (or to check it)."""
    if not text or not text.strip():
        raise PaletteError("The palette is empty.")
    if len(text) > MAX_TEXT:
        raise PaletteError("That palette is too long (20,000 characters at most).")
    product = units = None
    scale = offset = None
    entries = []
    for line_no, raw in enumerate(text.splitlines(), 1):
        line = re.split(r"[;#]|//", raw, maxsplit=1)[0].strip()
        if not line or ":" not in line:
            continue
        name, _, rest = line.partition(":")
        name, parts = name.strip().lower(), rest.split()
        if name == "product" and parts:
            product = parts[0].upper()
        elif name == "units" and parts:
            units = parts[0].upper()
        elif name in ("scale", "offset") and parts:
            try:
                number = float(parts[0])
            except ValueError as exc:
                raise PaletteError(f"Line {line_no}: {name} must be a number.") from exc
            if name == "scale":
                scale = number
            else:
                offset = number
        elif name in ("color", "color4", "solidcolor", "solidcolor4"):
            if not parts or not re.fullmatch(_NUM, parts[0]):
                raise PaletteError(f"Line {line_no}: a colour line starts with a value.")
            value = float(parts[0])
            width = 4 if name.endswith("4") else 3
            nums = parts[1:]
            if len(nums) < width:
                raise PaletteError(f"Line {line_no}: needs {width} colour numbers.")
            first = _ints(nums, width, line_no)
            second = _ints(nums[width:], width, line_no) if len(nums) >= 2 * width else None
            if width == 3:
                first = [*first, 255]
                second = [*second, 255] if second else None
            entries.append((value, tuple(first), tuple(second) if second else None,
                            name.startswith("solid")))  # fmt: skip
            if len(entries) > MAX_ENTRIES:
                raise PaletteError(f"Too many colour lines ({MAX_ENTRIES} at most).")
    found = GR_PRODUCTS.get(product or "")
    if product and not found:
        raise PaletteError(f"Product {product} isn't one the map draws (BR, BV, SRV, CC or ZDR).")
    moment = found or moment
    if moment not in MOMENTS:
        raise PaletteError("Say which product it's for: the file has no Product line.")
    if len(entries) < 2:
        raise PaletteError("A palette needs at least two Color lines.")
    entries.sort(key=lambda e: e[0])
    if scale is None:
        scale = UNIT_SCALES.get(units or "", 1.0) if moment == "VEL" else 1.0
    return {
        "moment": moment,
        "entries": entries,
        "scale": scale,
        "offset": offset or 0.0,
        "units": units or "",
    }


def gr_colormap(parsed):
    """colormap(values) for a parsed palette: data units in, (N, 4) RGBA out."""
    entries = parsed["entries"]
    starts = np.array([e[0] for e in entries], dtype=np.float64)
    c0 = np.array([e[1] for e in entries], dtype=np.float64)
    # The colour each band blends to at its end: its own second colour, the next entry's
    # colour, or (solid, or the last band) its own.
    c1 = np.empty_like(c0)
    for i, (_v, first, second, solid) in enumerate(entries):
        if solid:
            c1[i] = first
        elif second is not None:
            c1[i] = second
        elif i + 1 < len(entries):
            c1[i] = entries[i + 1][1]
        else:
            c1[i] = first
    ends = np.append(starts[1:], starts[-1])
    span = np.where(ends > starts, ends - starts, 1.0)
    scale, offset = parsed["scale"], parsed["offset"]

    def colormap(values):
        v = np.asarray(values, dtype=np.float64) * scale + offset
        idx = np.clip(np.searchsorted(starts, v, side="right") - 1, 0, len(starts) - 1)
        t = np.clip((v - starts[idx]) / span[idx], 0.0, 1.0)
        last = idx == len(starts) - 1
        t[last] = 0.0
        rgba = c0[idx] + (c1[idx] - c0[idx]) * t[:, None]
        out = np.clip(np.rint(rgba), 0, 255).astype(np.uint8)
        out[v < starts[0], 3] = 0
        return out

    return colormap


def gr_scale(parsed):
    """[value, css colour, label] stops for the map's colour bar, at most ~24."""
    entries = parsed["entries"]
    step = max(1, len(entries) // 24)
    picked = entries[::step]
    label_every = max(1, len(picked) // 6)
    unit = UNIT_LABELS.get(parsed["moment"], "")
    if parsed["moment"] == "VEL" and parsed["units"] == "MPH":
        unit = "mph"
    out = []
    for i, (value, color, _second, _solid) in enumerate(picked):
        label = ""
        if i % label_every == 0 or i == len(picked) - 1:
            label = f"{value:g}"
        out.append([value, "#{:02x}{:02x}{:02x}".format(*color[:3]), label])
    labelled = [s for s in out if s[2]]
    if labelled and unit:
        labelled[-1][2] += f" {unit}"
    return out


# --- site settings ---------------------------------------------------------------------


def _stored():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = row.value if row and isinstance(row.value, dict) else {}
    custom = [c for c in value.get("custom", []) if isinstance(c, dict) and c.get("id")]
    defaults = value.get("defaults") if isinstance(value.get("defaults"), dict) else {}
    return {"custom": custom, "defaults": defaults}


def _save(value, by=None):
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})


_PARSED = {}  # (id, version) -> Palette, so tiles don't re-parse the text


def _custom_palette(row):
    version = hashlib.sha1(row["text"].encode()).hexdigest()[:8]  # noqa: S324 - not security
    key = (row["id"], version)
    if key not in _PARSED:
        parsed = parse(row["text"], row.get("moment"))
        _PARSED[key] = Palette(
            row["id"],
            row["name"],
            parsed["moment"],
            gr_colormap(parsed),
            lambda parsed=parsed: gr_scale(parsed),
            version=version,
        )
    return _PARSED[key]


def palettes(moment, stored=None):
    """Built-in, then admin palettes, for one moment."""
    stored = stored or _stored()
    out = list(BUILTIN.get(moment, []))
    for row in stored["custom"]:
        if row.get("moment") != moment:
            continue
        try:
            out.append(_custom_palette(row))
        except PaletteError:
            continue  # checked when added; skip one that no longer parses
    return out


def default_id(moment, stored=None):
    stored = stored or _stored()
    wanted = stored["defaults"].get(moment)
    ids = [p.id for p in palettes(moment, stored)]
    return wanted if wanted in ids else BUILTIN[moment][0].id


def get(moment, pid=None, stored=None):
    """The palette to draw with: the one asked for, else the site default."""
    stored = stored or _stored()
    choices = palettes(moment, stored)
    for wanted in (pid, default_id(moment, stored)):
        for palette in choices:
            if palette.id == wanted:
                return palette
    return BUILTIN[moment][0]


def map_config():
    """For the live map: the choices per moment, the site defaults, and which products."""
    stored = _stored()
    return {
        "moments": PRODUCT_MOMENTS,
        "choices": {m: [[p.id, p.name, p.version] for p in palettes(m, stored)] for m in MOMENTS},
        "defaults": {m: default_id(m, stored) for m in MOMENTS},
    }


def add(name, text, moment=None, by=None):
    """Check and store an admin palette; returns its Palette."""
    name = (name or "").strip()[:60]
    if not name:
        raise PaletteError("Give the palette a name.")
    parsed = parse(text, moment)
    stored = _stored()
    taken = {p.name.lower() for p in palettes(parsed["moment"], stored)}
    if name.lower() in taken:
        raise PaletteError(f"There's already a {MOMENTS[parsed['moment']].lower()} palette "
                           f"called {name}.")  # fmt: skip
    pid = "c" + hashlib.sha1(f"{name}\n{text}".encode()).hexdigest()[:10]  # noqa: S324
    stored["custom"].append({"id": pid, "name": name, "moment": parsed["moment"], "text": text})
    _save(stored, by)
    return get(parsed["moment"], pid)


def remove(pid, by=None):
    stored = _stored()
    stored["custom"] = [c for c in stored["custom"] if c.get("id") != pid]
    stored["defaults"] = {m: v for m, v in stored["defaults"].items() if v != pid}
    _save(stored, by)


def set_defaults(choices, by=None):
    """choices: {moment: palette id}; unknown ids are ignored."""
    stored = _stored()
    for moment in MOMENTS:
        wanted = choices.get(moment)
        if wanted and wanted in [p.id for p in palettes(moment, stored)]:
            stored["defaults"][moment] = wanted
    _save(stored, by)


def rows():
    """For Config → Map → Radar colours."""
    stored = _stored()
    return [
        {
            "moment": m,
            "label": label,
            "palettes": palettes(m, stored),
            "default": default_id(m, stored),
        }
        for m, label in MOMENTS.items()
    ]


def url_param(palette):
    """Query string for a tile/image URL drawn with this palette ("" for the default look
    of a built-in, so existing cached URLs stay the same)."""
    if palette.builtin and palette is BUILTIN[palette.moment][0]:
        return ""
    return f"?p={palette.id}" + (f"&v={palette.version}" if palette.version else "")
