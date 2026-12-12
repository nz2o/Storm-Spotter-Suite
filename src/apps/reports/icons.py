"""Map icons for spotter reports, by what was seen (Config → Report icons).

Every observation kind has an icon: its built-in emoji (DEFAULT_EMOJI) unless an
administrator set another emoji or uploaded a small PNG. An administrator can also give an
exact combination of kinds its own icon (say Tornado + Hail). A report uses the icon of its
exact combination when there is one, else the icon of its most significant kind (the same
order that picks its headline and colour: tornado before hail before wind, ...).

The live maps, the map legend, the GR placefile of storm reports and Slack's report maps all
use the same choice (choose / for_report). The hazard colour still rings the icon.
"""

import hashlib
import io
import time
import unicodedata
from functools import lru_cache

from .observations import _HEADLINE_ORDER, KINDS

ICON_PX = 48  # uploaded pictures are stored at most this size (shown at 22-26 px)
MAX_UPLOAD_BYTES = 200 * 1024
MAX_UPLOAD_PX = 256
EMOJI_FONT = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"
DEFAULT_EMOJI = {
    "tornado": "🌪️",
    "funnel": "🔻",
    "tornado_uncertain": "❔",
    "wall_cloud": "🌀",
    "hail": "🧊",
    "wind": "💨",
    "flooding": "🌊",
    "damage_wind": "🌳",
    "damage_hail": "🪟",
    "damage_flood": "🏘️",
    "structural_damage": "🏚️",
    "damage_other": "⚠️",
    "rain": "🌧️",
    "snow": "❄️",
    "sleet": "🌨️",
    "freezing_rain": "🥶",
    "lightning": "⚡",
    "lightning_damage": "🌩️",
    "wind_nonsevere": "🍃",
    "temperature": "🌡️",
    "fog": "🌫️",
    "power_outage": "🕯️",
    "downed_lines": "🔌",
    "fire": "🔥",
    "safety": "🚨",
    "wreck": "🚗",
    "road_blocked": "🚧",
    "other": "📍",
}
# A report sent before observations existed has only a hazard.
HAZARD_KIND = {
    "tornado_funnel": "tornado",
    "hail": "hail",
    "wind_damage": "wind",
    "flooding": "flooding",
}
_FIRST = [kind for kind, _ in _HEADLINE_ORDER]
RANK = {k: i for i, k in enumerate(_FIRST + [k for k in KINDS if k not in _FIRST])}


class IconError(ValueError):
    pass


# --- checking what an administrator gives ---------------------------------------------------

_EMOJI_CATEGORIES = {"So", "Sk", "Mn", "Me", "Cf"}  # symbols, skin tones, VS16, keycap, ZWJ


def clean_emoji(text):
    """One emoji (a ZWJ sequence, flag, keycap or skin tone counts as one). IconError if not."""
    text = (text or "").strip()
    if not text:
        raise IconError("Type an emoji.")
    if len(text) > 12 or any(c.isspace() for c in text):
        raise IconError("Just one emoji, please.")
    keycap = "⃣" in text
    flag = all(0x1F1E6 <= ord(c) <= 0x1F1FF for c in text) and len(text) == 2
    for c in text:
        cat = unicodedata.category(c)
        if flag or cat in _EMOJI_CATEGORIES:
            continue
        if keycap and c in "0123456789#*":
            continue
        raise IconError(f"“{text}” isn't an emoji.")
    if not any(ord(c) >= 0x2000 for c in text):
        raise IconError(f"“{text}” isn't an emoji.")
    return text


def clean_png(data):
    """(png bytes, hash): a small PNG, re-encoded and shrunk to fit ICON_PX. IconError if not."""
    from PIL import Image, UnidentifiedImageError

    if len(data) > MAX_UPLOAD_BYTES:
        raise IconError(f"That picture is over {MAX_UPLOAD_BYTES // 1024} KB; icons are small.")
    try:
        image = Image.open(io.BytesIO(data))
        fmt = image.format
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise IconError("That isn't a PNG picture.") from exc
    if fmt != "PNG":
        raise IconError("Icons must be PNG pictures.")
    if image.width > MAX_UPLOAD_PX or image.height > MAX_UPLOAD_PX:
        raise IconError(
            f"That picture is {image.width}×{image.height} px; icons can be at most "
            f"{MAX_UPLOAD_PX}×{MAX_UPLOAD_PX} (about {ICON_PX}×{ICON_PX} is best)."
        )
    image = image.convert("RGBA")
    image.thumbnail((ICON_PX, ICON_PX), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    png = out.getvalue()
    return png, hashlib.sha256(png).hexdigest()[:16]


# --- the table ------------------------------------------------------------------------------

_cache = {"at": 0.0, "rows": None}
CACHE_SECONDS = 15  # other workers see a change within this long


def clear():
    _cache["rows"] = None


def _saved():
    from .models import ReportIcon

    now = time.monotonic()
    if _cache["rows"] is None or now - _cache["at"] > CACHE_SECONDS:
        _cache["rows"] = {
            tuple(r["kinds"]): r
            for r in ReportIcon.objects.values("id", "kinds", "emoji", "image_hash")
        }
        _cache["at"] = now
    return _cache["rows"]


def label(kinds):
    return " + ".join(KINDS[k][1] if k in KINDS else k for k in kinds)


def _entry(kinds, row):
    emoji = (row or {}).get("emoji") or (
        DEFAULT_EMOJI.get(kinds[0], "📍") if len(kinds) == 1 else ""
    )
    img_hash = (row or {}).get("image_hash") or ""
    return {
        "key": "+".join(kinds),
        "kinds": list(kinds),
        "label": label(kinds),
        "emoji": emoji or "📍",
        "id": (row or {}).get("id"),
        "hash": img_hash,
        "img": image_url(row["id"], img_hash) if img_hash else "",
    }


def image_url(pk, img_hash):
    from django.urls import reverse

    return reverse("report-icon", args=[pk], urlconf="spotter.urls_public") + f"?v={img_hash}"


def choose(kinds, hazard=None):
    """The icon for a report that saw these kinds (see the module docstring)."""
    saved = _saved()
    kinds = sorted({k for k in kinds if k in KINDS}, key=RANK.get)
    if not kinds:
        kinds = [HAZARD_KIND.get(hazard, "other")]
    combo = tuple(sorted(kinds))
    if len(combo) > 1 and combo in saved:
        return _entry(combo, saved[combo])
    first = (kinds[0],)
    return _entry(first, saved.get(first))


def for_report(report, observations=None):
    obs = observations if observations is not None else report.observations.all()
    return choose([o.kind for o in obs], getattr(report, "hazard_id", None))


def hazard_of(entry):
    """The hazard (and so the ring colour) a report with this icon's kinds gets."""
    first = sorted(entry["kinds"], key=RANK.get)[0]
    for kind, code in _HEADLINE_ORDER:
        if kind == first:
            return code
    return "non_severe" if KINDS.get(first, ("misc",))[0] == "non_severe" else "misc"


def signature():
    """Changes whenever any icon does (for cache keys and ?v= on the GR icon sheet)."""
    return tuple((e["key"], e["emoji"], e["hash"]) for e in every_entry())


def kind_rows():
    """Every kind, in the report form's order: (kind, label, category, entry, saved?)."""
    saved = _saved()
    return [
        (k, KINDS[k][1], KINDS[k][0], _entry((k,), saved.get((k,))), (k,) in saved) for k in KINDS
    ]


def combo_rows():
    saved = _saved()
    rows = [_entry(kinds, row) for kinds, row in saved.items() if len(kinds) > 1]
    return sorted(rows, key=lambda e: [RANK.get(k, 99) for k in e["kinds"]])


def every_entry():
    """All icons in use, single kinds first (for the GR icon sheet)."""
    return [row[3] for row in kind_rows()] + combo_rows()


# --- drawing them (GR placefile, Slack) ------------------------------------------------------


@lru_cache(maxsize=256)
def _emoji_image(emoji):
    """The emoji drawn by the colour emoji font, or None where it isn't installed."""
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype(EMOJI_FONT, 109)  # the only size this bitmap font has
    except OSError:
        return None
    canvas = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
    ImageDraw.Draw(canvas).text((10, 10), emoji, font=font, embedded_color=True)
    box = canvas.getbbox()
    return canvas.crop(box) if box else None


@lru_cache(maxsize=256)
def _stored_image(pk, img_hash):
    from PIL import Image

    from .models import ReportIcon

    data = ReportIcon.objects.filter(pk=pk).values_list("image", flat=True).first()
    if not data:
        return None
    return Image.open(io.BytesIO(bytes(data))).convert("RGBA")


def picture(entry, size):
    """The icon as an RGBA image fitting size×size, or None if it can't be drawn here."""
    from PIL import Image

    image = _stored_image(entry["id"], entry["hash"]) if entry.get("hash") else None
    if image is None:
        image = _emoji_image(entry["emoji"])
    if image is None:
        return None
    image = image.copy()
    image.thumbnail((size, size), Image.LANCZOS)
    return image


def badge(entry, size, ring="#000000"):
    """The icon on a white disc with a coloured ring (what the live map shows), size×size."""
    from PIL import Image, ImageDraw

    scale = 4
    big = size * scale
    disc = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ImageDraw.Draw(disc).ellipse(
        (scale, scale, big - scale, big - scale), fill="#ffffff", outline=ring, width=3 * scale
    )
    disc = disc.resize((size, size), Image.LANCZOS)
    inner = picture(entry, int(size * 0.66))
    if inner is not None:
        disc.alpha_composite(inner, ((size - inner.width) // 2, (size - inner.height) // 2))
    return disc
