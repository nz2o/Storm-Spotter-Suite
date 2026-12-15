"""The monitor owner's hard limits (FR-168), from the monitor's env file. No site can go past
them. Read at call time so tests can change them."""

import os

HARD_MAX_RETENTION_HOURS = 72  # owner decision 2026-12-14: never more than 72 hours


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def max_retention_hours():
    return max(1, min(_int("APRS_MAX_RETENTION_HOURS", 72), HARD_MAX_RETENTION_HOURS))


def size_cap_bytes():
    try:
        gb = float(os.environ.get("APRS_SIZE_CAP_GB", "5"))
    except ValueError:
        gb = 5.0
    return int(max(gb, 0.1) * 1024**3)


def max_area_km2():
    return _int("APRS_MAX_AREA_KM2", 3_000_000)


def server():
    """host:port of the APRS-IS server (filtered port)."""
    return os.environ.get("APRS_IS_SERVER", "rotate.aprs2.net:14580").strip()


def login_callsign():
    """Any callsign works for a read-only login; N0CALL unless the owner sets theirs."""
    return (os.environ.get("APRS_IS_CALLSIGN", "") or "N0CALL").strip().upper()[:9]


IDLE_SECONDS = (5, 300)


def idle_seconds(asked=None):
    """How often the idle listener (no site area yet) looks for a site's settings: the
    shortest any site asked for, else APRS_IDLE_SECONDS (default 10), within 5-300 s."""
    value = min(asked) if asked else _int("APRS_IDLE_SECONDS", 10)
    return max(IDLE_SECONDS[0], min(int(value), IDLE_SECONDS[1]))


def summary():
    return {
        "max_retention_hours": max_retention_hours(),
        "size_cap_bytes": size_cap_bytes(),
        "max_area_km2": max_area_km2(),
        "server": server(),
    }
