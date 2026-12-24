"""FCC ULS files loaded by hand (owner request 2026-12-23): for a server the FCC refuses
(its Akamai front answers HTTP 403 to some hosting providers' addresses), an administrator
downloads l_amat.zip, l_gmrs.zip or a daily file elsewhere and uploads it in Config → Map →
FCC ULS Data.

The browser sends it in pieces (CHUNK bytes each), so a 190 MB file isn't one long request
that a reverse proxy's body limit or the web worker's timeout would cut off; an interrupted
upload carries on from what arrived. The pieces are put together under MEDIA_ROOT, which the
web and worker containers share, and the worker loads the file (apps.uls.jobs.load_file).
"""

import json
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import redis
from django.conf import settings

from . import fcc

# Each piece fits under nginx's default 1 MB request limit, so no reverse proxy setting has
# to change: about 250 requests for the amateur file.
CHUNK = 768 * 1024
KEEP_SECONDS = 6 * 3600  # an unfinished upload is thrown away after this
META = "sss:uls:upload:{}"
EASTERN = ZoneInfo("America/New_York")  # the FCC's file times are Eastern
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class UploadError(Exception):
    pass


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=5, decode_responses=True)


def folder():
    path = Path(settings.MEDIA_ROOT) / "uls-uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def guess(name):
    """(service, full) from the FCC's file name, or (None, None): l_amat.zip, l_gmrs.zip,
    l_am_mon.zip .. l_gm_sun.zip."""
    base = name.lower().rsplit("/", 1)[-1]
    for service, files in fcc.SERVICES.items():
        if base.startswith(files["full"].removesuffix(".zip")):
            return service, True
        if base.startswith(files["daily"] + "_"):
            return service, False
    return None, None


def start(name, size, service, full, user):
    """A new upload: returns its token. The file's name and size are checked here, before
    anything is sent."""
    if service not in fcc.SERVICES:
        raise UploadError("Choose amateur or GMRS.")
    if not name.lower().endswith(".zip") or not NAME.match(name):
        raise UploadError("Choose the FCC's .zip file (l_amat.zip, l_gmrs.zip or a daily file).")
    if not 0 < size <= fcc.MAX_BYTES:
        raise UploadError("That file is empty, or far larger than the FCC's files are.")
    token = secrets.token_urlsafe(24)
    meta = {"name": name, "size": size, "service": service, "full": bool(full),
            "user": getattr(user, "pk", None), "started": time.time()}  # fmt: skip
    _redis().set(META.format(token), json.dumps(meta), ex=KEEP_SECONDS)
    _path(token).write_bytes(b"")
    return token


def meta(token):
    if not TOKEN.match(token or ""):
        return None
    try:
        text = _redis().get(META.format(token))
    except redis.RedisError:
        return None
    return json.loads(text) if text else None


def _path(token):
    if not TOKEN.match(token or ""):  # never a path outside the folder, whoever calls
        raise UploadError("That upload isn't known (it may have expired).")
    return folder() / f"{token}.zip.part"


def received(token):
    path = _path(token)
    return path.stat().st_size if path.exists() else 0


def add(token, offset, data):
    """Append one piece at `offset`. A piece already there (a retry) is accepted and ignored;
    one past the end is refused. Returns the bytes now held."""
    info = meta(token)
    if info is None:
        raise UploadError("That upload has expired or doesn't exist; start again.")
    have = received(token)
    if offset + len(data) <= have:
        return have  # sent twice
    if offset != have:
        raise UploadError(f"Expected the piece at {have}, got {offset}.")
    if have + len(data) > info["size"]:
        raise UploadError("More arrived than the file's size.")
    with _path(token).open("ab") as out:
        out.write(data)
    _redis().expire(META.format(token), KEEP_SECONDS)
    return have + len(data)


def finish(token):
    """All arrived: check it's a ULS zip, then rename it so the worker can load it. Returns
    (path, meta)."""
    info = meta(token)
    if info is None:
        raise UploadError("That upload has expired or doesn't exist; start again.")
    have = received(token)
    if have != info["size"]:
        raise UploadError(f"Only {have:,} of {info['size']:,} bytes arrived; send the rest.")
    path = _path(token)
    try:
        with path.open("rb") as fileobj:
            check(fcc.open_zip(fileobj, full=info["full"]), info["service"], info["full"])
    except fcc.FccError as exc:
        discard(token)
        raise UploadError(str(exc)) from exc
    ready = path.with_suffix("")  # <token>.zip
    path.rename(ready)
    _redis().delete(META.format(token))
    return ready, info


def check(archive, service, full, sample=500):
    """The licenses in it must be of the chosen service: a GMRS file loaded as amateur would
    otherwise replace every amateur license with nothing."""
    codes = set(fcc.SERVICES[service]["codes"])
    seen = set()
    for n, row in enumerate(fcc.headers(archive)):
        seen.add(row[3])
        if n >= sample:
            break
    if not seen:
        if full:
            raise fcc.FccError("The file has no license records.")
        return  # a daily file for a day without changes
    if not seen & codes:
        other = next((s for s, f in fcc.SERVICES.items() if seen & set(f["codes"])), None)
        label = {"amateur": "an amateur", "gmrs": "a GMRS"}
        hint = f" It looks like {label[other]} file." if other else ""
        raise fcc.FccError(f"That isn't {label[service]} file.{hint}")


def file_date(archive):
    """When the FCC made the file (aware datetime), from its "counts" file ("File Creation
    Date: Tue Dec 22 08:00:21 EST 2026") or else its newest entry, both Eastern time."""
    name = next((n for n in archive.namelist() if n.lower() == "counts"), None)
    if name:
        head = archive.read(name)[:200].decode("latin-1", "replace")
        found = re.search(r"Date:\s+\w{3}\s+(\w{3}\s+\d+\s+[\d:]+)\s+\w+\s+(\d{4})", head)
        if found:
            try:
                naive = datetime.strptime(f"{found[1]} {found[2]}", "%b %d %H:%M:%S %Y")
                return naive.replace(tzinfo=EASTERN)
            except ValueError:
                pass
    stamps = [i.date_time for i in archive.infolist() if not i.is_dir()]
    if not stamps:
        return None
    try:
        return datetime(*max(stamps)).replace(tzinfo=EASTERN)
    except ValueError:
        return None


def discard(token):
    for path in (_path(token), _path(token).with_suffix("")):
        path.unlink(missing_ok=True)
    try:
        _redis().delete(META.format(token))
    except redis.RedisError:
        pass


def sweep(now=None):
    """Throw away uploads abandoned for more than KEEP_SECONDS (from the hourly tick)."""
    now = now or time.time()
    gone = 0
    try:
        paths = list(folder().iterdir())
    except OSError:
        return 0
    for path in paths:
        try:
            if now - path.stat().st_mtime > KEEP_SECONDS:
                path.unlink()
                gone += 1
        except OSError:
            continue
    return gone
