"""GMRS channels (47 CFR §95.1763): a GMRS net is on a channel, not a typed frequency (owner
request 2026-12-08). Channels 15–22 are the main channels; 15R–22R are the same output
frequencies used through a repeater (the radio transmits 5 MHz higher)."""

from decimal import Decimal

_STEP = Decimal("0.025")
CHANNELS = {}
for n in range(1, 8):  # 462.5625 – 462.7125, shared with FRS
    CHANNELS[str(n)] = Decimal("462.5625") + _STEP * (n - 1)
for n in range(8, 15):  # 467.5625 – 467.7125 (interstitial, 0.5 W)
    CHANNELS[str(n)] = Decimal("467.5625") + _STEP * (n - 8)
for n in range(15, 23):  # 462.5500 – 462.7250
    CHANNELS[str(n)] = Decimal("462.5500") + _STEP * (n - 15)
for n in range(15, 23):  # repeater channels: same output, input +5 MHz
    CHANNELS[f"{n}R"] = CHANNELS[str(n)]

ORDER = [str(n) for n in range(1, 23)] + [f"{n}R" for n in range(15, 23)]


def clean(text):
    """ "18", "ch 18", "Channel 18r", "18R · WRQB638" → "18R"-style key, or None."""
    value = (text or "").strip().upper()
    for prefix in ("CHANNEL", "CH"):
        if value.startswith(prefix):
            value = value[len(prefix) :].strip()
            break
    value = value.split()[0] if value else ""
    value = value.rstrip(".,·")
    return value if value in CHANNELS else None


def for_frequency(mhz, repeater=False):
    """The channel for an output frequency (a repeater's → its R channel), or None."""
    for key in ORDER:
        if CHANNELS[key] == mhz and key.endswith("R") == repeater:
            return key
    return None


def label(key):
    return f"Channel {key} · {CHANNELS[key]:.4f} MHz" if key in CHANNELS else ""
