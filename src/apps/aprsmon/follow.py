"""Followed callsigns (FR-174): the people who use their APRS position as their live location.

A site sends its list with its settings (PUT /v1/config). Each entry is a callsign with an
SSID (``NZ2O-9``), a bare callsign (``NZ2O``: no SSID, i.e. SSID 0) or a callsign with
``-*`` (any SSID). The monitor always keeps the last position of a followed station heard
inside the site's area, whatever the category settings or Measure only; outside the area
it isn't heard, so tracking stops there. No Django imports: the app uses this too.
"""

import re

MAX_FOLLOWED = 5000
PATTERN = re.compile(r"^[A-Z0-9]{3,6}(-([0-9]{1,2}|\*))?$")


def clean(values):
    """The valid entries of a list, upper-cased, de-duplicated and sorted (None if it isn't a
    list of strings)."""
    if not isinstance(values, list | tuple) or not all(isinstance(v, str) for v in values):
        return None
    out = set()
    for value in values:
        value = value.strip().upper()
        if value.endswith("-0"):
            value = value[:-2]
        match = PATTERN.match(value)
        ssid = match.group(2) if match else None
        if match and (ssid in (None, "*") or int(ssid) <= 15):
            out.add(value)
    return sorted(out)


class Matcher:
    """Does a heard callsign match any followed entry?"""

    def __init__(self, patterns=()):
        self.exact = set()
        self.any_ssid = set()
        for p in patterns or ():
            if p.endswith("-*"):
                self.any_ssid.add(p[:-2])
            else:
                self.exact.add(p)

    def __bool__(self):
        return bool(self.exact or self.any_ssid)

    def terms(self):
        """For an APRS-IS g/ or b/ filter: exact calls, and CALL* for any SSID."""
        return sorted(self.exact) + sorted(f"{b}*" for b in self.any_ssid)

    def matches(self, callsign):
        call = (callsign or "").upper()
        if call.endswith("-0"):
            call = call[:-2]
        return call in self.exact or call.split("-", 1)[0] in self.any_ssid
