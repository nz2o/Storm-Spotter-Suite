"""Reading the FCC's ULS files for amateur radio and GMRS (FR-24).

The FCC publishes them only nationally, one set per radio service:
- amateur: the full file l_amat.zip (about 190 MB, weekly) and daily change files
  l_am_mon.zip .. l_am_sun.zip;
- GMRS (owner request 2026-12-17): l_gmrs.zip (about 57 MB) and l_gm_mon.zip .. l_gm_sun.zip.
Daily files (a few KB to a few hundred KB) hold every record of each license that changed
that day; a day without changes has only its "counts" file. GMRS files have no AM records.

Each zip holds pipe-separated .dat files; we read three:
- HD (license header): 2 USI, 5 callsign, 6 status (A active), 7 radio service (HA, HV),
  8 grant date, 9 expiry, 43 effective date, 44 last action (dates MM/DD/YYYY);
- EN (entity): 6 entity type (L licensee), 8 name, 9 first, 11 last, 16 street, 17 city,
  18 state, 19 ZIP, 20 PO box, 24 applicant type (I individual, B club ...);
- AM (amateur): 6 operator class, 9 trustee callsign, 16 previous callsign.

Lines end in CRLF. A few records contain a bare line break inside a field, so a line with
too few fields is joined to the next.
"""

import io
import logging
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from django.conf import settings

from apps.core import upstream

logger = logging.getLogger(__name__)

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_BYTES = 1024 * 1024 * 1024  # the amateur file is about 190 MB; refuse anything absurd
FIELDS = {"HD": 59, "EN": 30, "AM": 18}
# Our service -> its files and the FCC radio service codes kept from them.
SERVICES = {
    "amateur": {"full": "l_amat.zip", "daily": "l_am", "codes": ["HA", "HV"]},  # HV: vanity
    "gmrs": {"full": "l_gmrs.zip", "daily": "l_gm", "codes": ["ZA"]},
}
TIMEOUT = httpx.Timeout(60, read=300)


class FccError(Exception):
    pass


def full_url(service="amateur"):
    return f"{settings.ULS_BASE_URL}/complete/{SERVICES[service]['full']}"


def daily_url(day, service="amateur"):
    return f"{settings.ULS_BASE_URL}/daily/{SERVICES[service]['daily']}_{day}.zip"


def _headers():
    return {"User-Agent": f"storm-spotter-suite (+{settings.PUBLIC_BASE_URL})"}


# The FCC rate-limits its file server (owner, 2026-12-17). Requests are spaced out, a 429
# (or 503) starts the shared upstream cooldown (Config → Status shows it), and nothing is
# asked of the FCC until the cooldown is over.
PAUSE = 1.0
BLOCKED = (
    "The FCC is refusing this server's address (HTTP 403, from its Akamai front; it does "
    "this to some hosting providers). Download the file elsewhere and load it by hand below."
)
_last_request = 0.0


def _before(url):
    global _last_request
    host = httpx.URL(url).host
    wait = upstream.cooldown_remaining(host)
    if wait:
        if upstream.pause_reason(host) == "blocked":
            raise FccError(BLOCKED + f" Not asking again for {max(wait // 60, 1)} min.")
        raise FccError(f"The FCC asked us to slow down; trying again in {wait} s or later.")
    gap = PAUSE - (time.monotonic() - _last_request)
    if gap > 0:
        time.sleep(gap)
    _last_request = time.monotonic()
    return host


def _after(host, response):
    status = response.status_code
    retry = upstream.parse_retry_after(response.headers.get("retry-after"))
    outcome = upstream.outcome_for_status(status)
    if status == 503 and retry:
        outcome = "rate_limited"
    upstream.record(host, outcome, retry_after=retry, detail="uls")
    if outcome == "rate_limited":
        raise FccError("The FCC asked us to slow down (rate limited); trying again later.")
    if status == 403:
        raise FccError(BLOCKED)


def last_modified(url):
    """The file's Last-Modified time (UTC), or None if the server doesn't say."""
    host = _before(url)
    try:
        response = httpx.head(url, headers=_headers(), timeout=30, follow_redirects=True)
    except httpx.HTTPError as exc:
        upstream.record(host, "timeout", detail="uls")
        raise FccError(f"Couldn't reach the FCC ({type(exc).__name__}).") from exc
    _after(host, response)
    if response.status_code >= 400:
        raise FccError(
            f"The FCC answered HTTP {response.status_code} for {url.rsplit('/', 1)[-1]}."
        )
    return _parse_date(response.headers.get("last-modified"))


def _parse_date(text):
    try:
        when = parsedate_to_datetime(text) if text else None
    except (TypeError, ValueError):
        return None
    return when.astimezone(UTC) if when else None


def download(url):
    """Download to a temporary file; returns (file object positioned at 0, Last-Modified).
    The caller closes it (it's deleted then)."""
    host = _before(url)
    out = tempfile.TemporaryFile(prefix="uls-")
    size = 0
    try:
        with httpx.stream(
            "GET", url, headers=_headers(), timeout=TIMEOUT, follow_redirects=True
        ) as response:
            _after(host, response)
            response.raise_for_status()
            modified = _parse_date(response.headers.get("last-modified"))
            for chunk in response.iter_bytes(1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise FccError("The download is far larger than the FCC's file should be.")
                out.write(chunk)
    except httpx.HTTPError as exc:
        out.close()
        raise FccError(
            f"Couldn't download {url.rsplit('/', 1)[-1]} ({type(exc).__name__})."
        ) from exc
    except BaseException:
        out.close()
        raise
    out.seek(0)
    return out, modified


def open_zip(fileobj, full=True):
    """The full file must have license headers and entities. A daily file for a day with no
    changes holds only its "counts" file: that's an empty change set, not an error."""
    try:
        archive = zipfile.ZipFile(fileobj)
    except zipfile.BadZipFile as exc:
        raise FccError("That isn't a ULS zip file.") from exc
    names = {n.upper() for n in archive.namelist()}
    if full and ("HD.DAT" not in names or "EN.DAT" not in names):
        raise FccError("The zip doesn't have the HD and EN files a ULS file should.")
    if not full and not names & {"HD.DAT", "COUNTS"}:
        raise FccError("That isn't a ULS daily file.")
    return archive


def records(archive, kind):
    """Each record of one .dat file as a list of fields (1-based positions are index + 1)."""
    name = next((n for n in archive.namelist() if n.upper() == f"{kind}.DAT"), None)
    if name is None:
        return
    want = FIELDS[kind]
    with archive.open(name) as raw:
        text = io.TextIOWrapper(raw, encoding="latin-1", newline="")
        pending = ""
        for line in text:
            line = line.rstrip("\r\n")
            if pending:
                line = pending + " " + line
                pending = ""
            fields = line.split("|")
            if len(fields) < want and line.startswith(kind + "|"):
                pending = line  # a line break inside a field: join the next line
                continue
            if fields and fields[0] == kind:
                yield fields
        if pending:
            yield pending.split("|")


def _field(fields, n):
    return fields[n - 1].strip() if len(fields) >= n else ""


def _date(text):
    try:
        return datetime.strptime(text, "%m/%d/%Y").date() if text else None
    except ValueError:
        return None


def headers(archive):
    """HD records: (usi, callsign, status, service, granted, expires, last_action)."""
    for f in records(archive, "HD"):
        try:
            usi = int(_field(f, 2))
        except ValueError:
            continue
        yield (
            usi,
            _field(f, 5).upper()[:10],
            _field(f, 6),
            _field(f, 7),
            _date(_field(f, 8)),
            _date(_field(f, 9)),
            _date(_field(f, 44)) or _date(_field(f, 43)),
        )


def entities(archive):
    """EN licensee records: (usi, name, first, last, street, po_box, city, state, zip,
    applicant_type)."""
    for f in records(archive, "EN"):
        if _field(f, 6) != "L":
            continue
        try:
            usi = int(_field(f, 2))
        except ValueError:
            continue
        yield (
            usi,
            _field(f, 8)[:200],
            _field(f, 9)[:40],
            _field(f, 11)[:60],
            _field(f, 16)[:120],
            _field(f, 20)[:40],
            _field(f, 17)[:60],
            _field(f, 18).upper()[:2],
            _field(f, 19)[:10],
            _field(f, 24)[:1],
        )


def amateurs(archive):
    """AM records: (usi, operator_class, trustee_callsign, previous_callsign)."""
    for f in records(archive, "AM"):
        try:
            usi = int(_field(f, 2))
        except ValueError:
            continue
        yield (usi, _field(f, 6)[:1], _field(f, 9).upper()[:10], _field(f, 16).upper()[:10])
