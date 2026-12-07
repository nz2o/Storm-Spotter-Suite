"""Adding, fetching and refreshing placefiles and their icon/image files."""

import io
import logging
import posixpath
from datetime import timedelta
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from django.db import transaction
from django.utils import timezone

from apps.core import safe_fetch

from . import config
from .models import Placefile, PlacefileAsset
from .parse import PlacefileError, parse

logger = logging.getLogger(__name__)

ASSET_MAX_BYTES = 1024 * 1024
ASSET_MAX_PIXELS = 4096 * 4096
ASSET_REFETCH = timedelta(hours=1)
MIN_REFRESH, DEFAULT_REFRESH = 30, 300


class PlacefileProblem(ValueError):
    pass


def _user_agent():
    from apps.reports.geocode import _user_agent as agent

    return agent()


# --- images ---------------------------------------------------------------------------------


def encode_image(data, black_transparent=True):
    """(png bytes, width, height) of an uploaded/fetched image, re-encoded (PNG, JPG, TIF,
    TGA, GIF in). Icon sheets: pure black becomes transparent, as in GR programs."""
    import warnings

    from PIL import Image

    if len(data) > ASSET_MAX_BYTES:
        raise PlacefileProblem("Image is larger than 1 MB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
            if image.width * image.height > ASSET_MAX_PIXELS:
                raise PlacefileProblem("Image is too large (over 4096 × 4096).")
            image = image.convert("RGBA")
    except PlacefileProblem:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PlacefileProblem("Not an image that can be read.") from exc
    if black_transparent:
        import numpy as np

        pixels = np.array(image)
        black = (pixels[:, :, 0] == 0) & (pixels[:, :, 1] == 0) & (pixels[:, :, 2] == 0)
        pixels[black, 3] = 0
        image = Image.fromarray(pixels, "RGBA")
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue(), image.width, image.height


def _is_icon_sheet(parsed, name):
    return any(f.get("file") == name for f in (parsed.get("iconfiles") or {}).values())


def _store_asset(placefile, name, data):
    png, width, height = encode_image(data, _is_icon_sheet(placefile.parsed, name))
    PlacefileAsset.objects.update_or_create(
        placefile=placefile,
        name=name,
        defaults={"data": png, "width": width, "height": height, "content_type": "image/png"},
    )


def _base(name):
    return posixpath.basename(name.replace("\\", "/")).lower()


def is_remote(name):
    return name.lower().startswith(("http://", "https://", "ftp://"))


def missing_assets(placefile):
    have = set(placefile.assets.values_list("name", flat=True))
    return [n for n in (placefile.parsed or {}).get("assets", []) if n not in have]


# --- text -----------------------------------------------------------------------------------


def _apply(placefile, text):
    try:
        parsed = parse(text, config.max_bytes())
    except PlacefileError as exc:
        raise PlacefileProblem(str(exc)) from exc
    placefile.text = text if isinstance(text, str) else text.decode("utf-8", errors="replace")
    placefile.parsed = parsed
    if not placefile.name:
        placefile.name = (parsed.get("title") or "Placefile")[:200]
    if not placefile.refresh_override:
        placefile.refresh_seconds = max(MIN_REFRESH, parsed.get("refresh") or DEFAULT_REFRESH)
    return parsed


def create_upload(owner, name, text, files=None, by=None):
    """A placefile from an uploaded file; files: {file name: bytes} of its icons/images,
    matched to what the placefile refers to by file name. owner None = site-wide."""
    if owner is not None:
        limit = config.get()["user_max"]
        if Placefile.objects.filter(owner=owner).count() >= limit:
            raise PlacefileProblem(f"You can have up to {limit} placefiles.")
    if len(text) > config.max_bytes():
        raise PlacefileProblem(f"The placefile is larger than {config.get()['max_mb']} MB.")
    placefile = Placefile(
        owner=owner, name=(name or "").strip()[:200], kind=Placefile.Kind.UPLOAD,
        created_by=by, modified_by=by,
    )  # fmt: skip
    _apply(placefile, text)
    placefile.fetched_at = placefile.attempted_at = timezone.now()
    with transaction.atomic():
        placefile.save()
        problems = attach_files(placefile, files or {})
    return placefile, problems


def attach_files(placefile, files):
    """Store uploaded icon/image files the placefile refers to. Returns problems found."""
    problems = []
    by_base = {_base(n): data for n, data in files.items()}
    for name in placefile.parsed.get("assets", []):
        if placefile.owner_id is not None and is_remote(name):
            continue  # a user's placefile never loads anything from the internet
        data = by_base.get(_base(name))
        if data is None:
            continue
        try:
            _store_asset(placefile, name, data)
        except PlacefileProblem as exc:
            problems.append(f"{_base(name)}: {exc}")
    return problems


def replace_text(placefile, text, files=None, by=None):
    with transaction.atomic():
        _apply(placefile, text)
        placefile.fetched_at = placefile.attempted_at = timezone.now()
        placefile.fetch_error = ""
        placefile.modified_by = by
        placefile.save()
        return attach_files(placefile, files or {})


# --- URL placefiles -------------------------------------------------------------------------


def request_url(placefile):
    """The URL with GR-style parameters (?version=1.2&lat=…&lon=…) if asked for."""
    if not placefile.send_location:
        return placefile.url
    from apps.alerts.models import Office

    office = Office.objects.filter(is_primary=True).exclude(boundary__isnull=True).first()
    lat, lon = (33.5, -86.8)
    if office is not None:
        c = office.boundary.centroid
        lat, lon = round(c.y, 3), round(c.x, 3)
    parts = urlsplit(placefile.url)
    extra = urlencode({"version": "1.2", "lat": lat, "lon": lon})
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _check_not_web_page(data, ctype):
    """A web page instead of a placefile: say so instead of drawing nothing. Some servers
    (e.g. ones that give placefiles only to Gibson Ridge programs) answer other clients
    with a page explaining that."""
    head = data[:2000].lstrip().lower()
    looks_html = head.startswith((b"<!doctype", b"<html", b"<head", b"<body")) or (
        ctype == "text/html" and b"<" in head[:200] and b"\nline:" not in head
        and b"title:" not in head and b"icon:" not in head and b"object:" not in head
    )  # fmt: skip
    if not looks_html:
        return
    import re

    text = re.sub(r"<[^>]+>", " ", data[:600].decode("utf-8", errors="replace"))
    text = " ".join(text.split())[:200]
    raise PlacefileProblem(
        "The server sent a web page, not a placefile"
        + (f" (it says: “{text}”)" if text else "")
        + ". Some placefile servers only answer Gibson Ridge programs; ask the site for a "
        "feed other clients may use."
    )


def fetch(placefile, now=None):
    """Fetch a URL placefile and the icon/image files it refers to. On failure the last
    good copy stays and the error is recorded. Returns True on success."""
    now = now or timezone.now()
    allow_private = config.get()["allow_private"]
    placefile.attempted_at = now
    try:
        data, final_url, ctype = safe_fetch.get(
            request_url(placefile), config.max_bytes(), _user_agent(),
            allow_private=allow_private,
            accept="text/plain, */*",
        )  # fmt: skip
        _check_not_web_page(data, ctype)
        _apply(placefile, data)
    except (safe_fetch.FetchError, PlacefileProblem) as exc:
        placefile.fetch_error = str(exc)[:500]
        placefile.save(update_fields=["attempted_at", "fetch_error"])
        logger.info("Placefile %s fetch failed: %s", placefile.pk, exc)
        return False
    placefile.fetched_at = now
    placefile.fetch_error = ""
    placefile.save()
    asset_errors = _fetch_assets(placefile, final_url, allow_private, now)
    if asset_errors:
        placefile.fetch_error = ("Icons/images: " + "; ".join(asset_errors))[:500]
        placefile.save(update_fields=["fetch_error"])
    return True


def _fetch_assets(placefile, base_url, allow_private, now):
    errors = []
    current = {a.name: a.fetched_at for a in placefile.assets.only("name", "fetched_at")}
    for name in placefile.parsed.get("assets", []):
        fetched = current.get(name)
        if fetched and now - fetched < ASSET_REFETCH:
            continue
        try:
            data, _url, _ctype = safe_fetch.get(
                urljoin(base_url, name.replace("\\", "/")), ASSET_MAX_BYTES, _user_agent(),
                allow_private=allow_private, accept="image/*",
            )  # fmt: skip
            _store_asset(placefile, name, data)
        except (safe_fetch.FetchError, PlacefileProblem) as exc:
            errors.append(f"{_base(name)}: {exc}")
    return errors


def is_stale(placefile, now=None):
    now = now or timezone.now()
    last = placefile.attempted_at
    return last is None or now - last >= timedelta(seconds=placefile.refresh_seconds)


def refresh_due(now=None):
    """Fetch every enabled URL placefile whose refresh time has come and that someone is
    looking at (or that's drawn on Slack maps); idle ones aren't polled (polling feed)."""
    from . import demand

    now = now or timezone.now()
    fetched = 0
    for placefile in Placefile.objects.filter(kind=Placefile.Kind.URL, is_enabled=True):
        if not placefile.on_slack and not demand.wanted(placefile.pk):
            continue
        last = placefile.attempted_at
        if last is not None and now - last < timedelta(seconds=placefile.refresh_seconds):
            continue
        fetch(placefile, now)
        fetched += 1
    return fetched
