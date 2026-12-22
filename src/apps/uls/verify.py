"""Callsign checks against the FCC's license data (owner request 2026-12-21).

Wherever a callsign is shown (profiles and the directory, net rosters, storm reports, APRS
and the map), a mark says what the FCC's ULS data says about it:

- ✅ an active license (status A) not past its expiry date;
- ❌ no active license: cancelled, expired, terminated (where revocations end), parent
  station cancelled, or no license on record at all;
- ‼️ pending legal status (L) or termination pending (X): the FCC is acting on it;
- ⏳ in place of ✅ for an active license expiring within Config's window (30 days by
  default, or 60, 90 or off): still valid, a reminder to renew. Not a map marker badge.

The FCC has no "suspended" status, and its enforcement actions (notices of apparent
liability, forfeitures) aren't in the license data; L and X are what the data shows.

Only services whose FCC data is loaded (Config → FCC ULS Data) give a verdict: an amateur-
looking callsign with no amateur data, or a GMRS one with no GMRS data, gets no mark. The
part checked is the base callsign: APRS SSIDs (-9), GMRS unit numbers (/2), portable
prefixes or suffixes (VE3/W4ABC, W4ABC/P) and D-STAR module letters (KD4SAM B, W4ABC  G)
are set aside. Special event 1x1 callsigns aren't in ULS, so they show ❌.

Verdicts are cached for an hour per callsign; ``prime`` looks a list up at once.

``name_notes`` compares the licensee's name on the FCC record with the name a member
registered with, for a note on their profile when the first or last name isn't in it.
A difference can be normal (a nickname, a married name); a person looks and judges.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass

from django.core.cache import cache
from django.utils import timezone
from django.utils.html import format_html

CACHE_SECONDS = 3600
CACHE_KEY = "uls:verify:{}"
AMATEUR = re.compile(r"^[AKNW][A-Z]?[0-9][A-Z]{1,3}$")
GMRS = re.compile(r"^(W[A-Z]{3}[0-9]{3}|K[A-Z]{2}[0-9]{4})$")
MARKS = {"ok": "✅", "soon": "⏳", "bad": "❌", "flag": "‼️"}
FLAG_STATUSES = ("L", "X")


@dataclass(frozen=True)
class Verdict:
    state: str  # "ok", "soon" (expiring), "bad", "flag", or "" (no verdict)
    title: str = ""  # what the mark's tooltip says

    @property
    def mark(self):
        return MARKS.get(self.state, "")

    def as_dict(self):
        return {**asdict(self), "mark": self.mark} if self.state else None


NONE = Verdict("")


def base(callsign):
    """The callsign to look up: "kd4sam-9" → "KD4SAM", "VE3/W4ABC" → "W4ABC",
    "WRQB638/2" → "WRQB638", D-STAR's "KD4SAM B" (padded to 8, module letter last) →
    "KD4SAM"; "" when nothing in it looks like a callsign."""
    parts = re.split(r"[^A-Z0-9]+", (callsign or "").upper())
    for part in sorted(parts, key=len, reverse=True):
        if AMATEUR.match(part) or GMRS.match(part):
            return part
    return ""


def _service(call):
    return "gmrs" if GMRS.match(call) else "amateur"


def loaded_services():
    """Services whose full FCC file has been loaded at least once."""
    from . import config

    return {s for s in ("amateur", "gmrs") if config.service_state(s).get("full_loaded_at")}


def _verdicts(calls, services, soon_days=0):
    from .models import Inactive, License
    from .views import CLASSES

    today = timezone.localdate()
    out = {}
    for lic in License.objects.filter(callsign__in=calls).only(
        "callsign", "service", "operator_class", "expires", "applicant_type"
    ):
        label = "GMRS" if lic.service == "gmrs" else CLASSES.get(lic.operator_class, "")
        if lic.expires and lic.expires < today:
            out[lic.callsign] = Verdict("bad", f"FCC license expired {lic.expires:%b %-d, %Y}")
        elif lic.expires and soon_days and (lic.expires - today).days <= soon_days:
            days = (lic.expires - today).days
            when = "today" if days == 0 else "in 1 day" if days == 1 else f"in {days} days"
            words = ", ".join(w for w in (label, f"expires {lic.expires:%b %-d, %Y}, {when}") if w)
            out[lic.callsign] = Verdict("soon", f"FCC license active ({words})")
        else:
            words = ", ".join(w for w in (label, f"expires {lic.expires:%b %-d, %Y}"
                                          if lic.expires else "") if w)  # fmt: skip
            title = "FCC license active" + (f" ({words})" if words else "")
            out[lic.callsign] = Verdict("ok", title)
    for row in Inactive.objects.filter(callsign__in=[c for c in calls if c not in out]):
        what = Inactive.Status(row.status).label if row.status in Inactive.Status.values else (
            f"status {row.status}")  # fmt: skip
        when = f" ({row.last_action:%b %-d, %Y})" if row.last_action else ""
        state = "flag" if row.status in FLAG_STATUSES else "bad"
        out[row.callsign] = Verdict(state, f"FCC license {what.lower()}{when}")
    for call in calls:
        if call not in out:
            out[call] = (
                Verdict("bad", "No FCC license on record") if _service(call) in services else NONE
            )
    return out


def _soon_days():
    from . import config

    return config.get()["expiring_days"]


def prime(callsigns):
    """{original callsign: Verdict} for many at once (cached per base callsign)."""
    bases = {c: base(c) for c in callsigns if c}
    wanted = {b for b in bases.values() if b}
    found = {}
    if wanted:
        cached = cache.get_many([CACHE_KEY.format(b) for b in wanted])
        for b in wanted:
            hit = cached.get(CACHE_KEY.format(b))
            if hit is not None:
                found[b] = Verdict(*hit)
        missing = wanted - set(found)
        if missing:
            services = loaded_services()
            if services:
                fresh = _verdicts(sorted(missing), services, _soon_days())
            else:
                fresh = dict.fromkeys(missing, NONE)
            cache.set_many(
                {CACHE_KEY.format(b): (v.state, v.title) for b, v in fresh.items()},
                CACHE_SECONDS,
            )
            found.update(fresh)
    return {c: found.get(b, NONE) if b else NONE for c, b in bases.items()}


def check(callsign):
    return prime([callsign]).get(callsign, NONE) if callsign else NONE


def badge(callsign):
    """The mark as HTML (a span with a tooltip), or "" with no verdict."""
    v = check(callsign)
    if not v.state:
        return ""
    return format_html(
        '<span class="cs-check cs-{}" title="{}" aria-label="{}">{}</span>',
        v.state,
        v.title,
        v.title,
        v.mark,
    )


def _plain(text):
    """Lower case, accents and punctuation gone, single spaces: "O'Brien-Núñez" → "obrien nunez"."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = re.sub(r"['’.]", "", text)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def name_mismatch(lic, registered):
    """The FCC record's name when its first or last name isn't in the registered name, else "".
    A club or other entity license (no first and last name) always gives its name."""
    fcc_name = (
        " ".join(w for w in (lic.first_name, lic.last_name) if w).strip()
        or (lic.name or "").strip()
    )
    if not fcc_name:
        return ""
    if not (lic.first_name or lic.last_name):
        return fcc_name
    have = f" {_plain(registered)} "
    for part in (lic.first_name, lic.last_name):
        p = _plain(part)
        if p and f" {p} " not in have:
            return fcc_name
    return ""


def name_notes(user):
    """[(callsign, FCC name)] for the member's amateur and GMRS callsigns whose active FCC
    license is in a name that doesn't match the one they registered with."""
    from .models import License

    calls = {base(c): c for c in (user.callsign, user.gmrs_callsign) if c and base(c)}
    if not calls:
        return []
    registered = user.get_full_name()
    notes = []
    for lic in License.objects.filter(callsign__in=list(calls)).order_by("service"):
        fcc_name = name_mismatch(lic, registered)
        if fcc_name:
            notes.append((calls[lic.callsign], fcc_name))
    return notes


def flag_bad(rows, key="callsign"):
    """Add "cs" (the verdict's dict) to each row (a dict) whose callsign is ❌ or ‼️, for a
    badge on its map marker; good and unknown callsigns get nothing. One cached lookup."""
    rows = [r for r in rows if r.get(key)]
    if not rows:
        return
    verdicts = prime({r[key] for r in rows})
    for r in rows:
        v = verdicts.get(r[key], NONE)
        if v.state in ("bad", "flag"):
            r["cs"] = v.as_dict()
