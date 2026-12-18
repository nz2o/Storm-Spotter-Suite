"""Coordinates pasted from Google Maps (owner request 2026-12-17), for pinning an address:

- the right-click copy: "39.15804, -75.52317" (or with a space, or "lat lon");
- degrees, minutes, seconds as Google shows them: 39°09'28.9"N 75°31'23.4"W;
- a Google Maps link with "@39.15804,-75.52317,17z" (or "?q=39.15,-75.52") in it.

uls-fix.js does the same in the browser, so the pin moves as soon as they're pasted.
"""

import re

_DMS = re.compile(
    r"(\d+(?:\.\d+)?)\s*°\s*(?:(\d+(?:\.\d+)?)\s*['′]\s*)?(?:(\d+(?:\.\d+)?)\s*[\"″]\s*)?([NSEW])",
    re.IGNORECASE,
)
_AT = re.compile(r"[@=](-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)")
_PAIR = re.compile(r"^\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*\)?\s*$")


def _ok(lat, lon):
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def parse(text):
    """(lat, lon) from pasted text, or None."""
    text = (text or "").strip()
    if not text:
        return None
    dms = _DMS.findall(text)
    if len(dms) == 2:
        values = {}
        for deg, minutes, seconds, hemi in dms:
            value = float(deg) + float(minutes or 0) / 60 + float(seconds or 0) / 3600
            hemi = hemi.upper()
            values["lat" if hemi in "NS" else "lon"] = -value if hemi in "SW" else value
        if "lat" in values and "lon" in values:
            return _ok(values["lat"], values["lon"])
    for pattern in (_AT, _PAIR):
        found = pattern.search(text)
        if found:
            return _ok(float(found.group(1)), float(found.group(2)))
    return None
