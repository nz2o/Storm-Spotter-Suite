"""Storm report photos and share links (FR-56, FR-105, FR-108, FR-117; owner decisions
2026-12-04, settings in photo_config.py).

- Uploads are re-encoded as JPEG without their metadata (GPS, camera, serial number),
  turned upright and, unless Config says full size, shrunk; a thumbnail is made. The photo's
  own time and GPS are kept in the database for net control / public safety only. The file
  as sent is kept only if Config says so (privileged download only: it has the metadata).
- Links: shown as links; when Config says so, a copy of the image is also fetched once
  (public internet addresses only, size-capped) and stored like an upload.
- Who sees photos: approved, signed-in users (FR-105), or anyone holding that report's
  share link (FR-117). A moderator can hide one photo; hidden ones stay visible to
  moderators, net control and public safety.
- Files live in the storage each photo was saved to, so switching Config → Photos' storage
  later doesn't strand older photos.
"""

import io
import ipaddress
import logging
import secrets
import socket
import uuid
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone
from urllib.parse import urljoin

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import photo_config
from .models import ReportPhoto, ShareLink, SpotterReport

log = logging.getLogger(__name__)
MB = 1024 * 1024
THUMB_PX = 480
MAX_PIXELS = 80_000_000  # larger than any phone camera; refuses decompression bombs
FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "GIF"}  # what the browser and Pillow agree on
UPLOAD_GRACE = timedelta(minutes=60)  # photos following a new report from the device queue
FETCH_TIMEOUT = 10


class PhotoError(Exception):
    pass


# --- storage --------------------------------------------------------------------------------
_storages = {}


def forget_storages():
    """Config changed: rebuild the S3 client next time (local storage stays)."""
    _storages.pop("s3", None)


def storage(name):
    if name in _storages:
        return _storages[name]
    if name == "local":
        from django.core.files.storage import storages as configured

        backend = type(configured["default"])
        store = backend(location=str(settings.MEDIA_ROOT / "photos"), base_url=None)
    elif name == "s3":
        store = _s3_storage(photo_config.get())
    else:
        raise PhotoError(f"Unknown photo storage {name!r}.")
    _storages[name] = store
    return store


def _s3_storage(cfg):
    from apps.core.crypto import SecretUnavailable, decrypt

    if not photo_config.s3_ready(cfg):
        raise PhotoError("S3 photo storage isn't set up (Config → Photos).")
    try:
        secret = decrypt(cfg["s3_secret_encrypted"])
    except SecretUnavailable as exc:
        raise PhotoError("The S3 secret key can't be read; enter it again in Config.") from exc
    from storages.backends.s3 import S3Storage

    options = {
        "bucket_name": cfg["s3_bucket"],
        "access_key": cfg["s3_access_key"],
        "secret_key": secret,
        "location": cfg["s3_prefix"].strip("/"),
        "default_acl": None,
        "querystring_auth": True,
        "querystring_expire": 300,
        "file_overwrite": False,
        "signature_version": "s3v4",
    }
    if cfg["s3_region"]:
        options["region_name"] = cfg["s3_region"]
    if cfg["s3_endpoint"]:
        options["endpoint_url"] = cfg["s3_endpoint"]
    if cfg["s3_addressing"] != "auto":
        options["addressing_style"] = cfg["s3_addressing"]
    return S3Storage(**options)


def check_storage(name):
    """Write, read back and delete a small file. Returns None or the problem."""
    try:
        store = storage(name)
        saved = store.save(f"_check/{uuid.uuid4().hex}.txt", ContentFile(b"storm-spotter-suite"))
        with store.open(saved, "rb") as fh:
            ok = fh.read() == b"storm-spotter-suite"
        store.delete(saved)
        return None if ok else "Read back something different."
    except Exception as exc:  # noqa: BLE001  (shown to the administrator)
        return f"{type(exc).__name__}: {exc}"[:300]


def _delete_files(backend, names):
    if not backend:
        return
    try:
        store = storage(backend)
    except PhotoError:
        return
    for name in names:
        if name:
            try:
                store.delete(name)
            except Exception:  # noqa: BLE001
                log.warning("Couldn't delete photo file %s from %s", name, backend)


def delete_files(photo):
    _delete_files(photo.storage, [photo.file_name, photo.thumb_name, photo.original_name])


def photo_deleted(sender, instance, **kwargs):
    """post_delete: a removed photo (or a report an administrator deleted) takes its files
    with it, once the deletion is committed, and its copy in Slack."""
    if instance.file_name:
        names = [instance.file_name, instance.thumb_name, instance.original_name]
        transaction.on_commit(lambda: _delete_files(instance.storage, names))
    forget_in_slack([instance.slack_file_id])


def forget_in_slack(file_ids):
    """Delete the bot's uploads of photos that shouldn't be in Slack any more."""
    file_ids = [f for f in file_ids if f]
    if not file_ids:
        return
    from apps.slack.tasks import delete_slack_files

    transaction.on_commit(lambda: delete_slack_files.delay(file_ids))


def read_bytes(photo, variant="full"):
    name = photo.thumb_name if variant == "thumb" else photo.file_name
    with storage(photo.storage).open(name, "rb") as fh:
        return fh.read()


# Webhook mode: Slack shows a photo from a link it fetches itself, so it gets a signed,
# unlisted URL that stops working when the photo is hidden or the report removed.
def slack_url(photo):
    from django.core import signing
    from django.urls import reverse

    token = signing.Signer(salt="reports.slack-photo").sign(str(photo.pk))
    return settings.PUBLIC_BASE_URL + reverse("slack-photo", args=[token])


def photo_for_slack_token(token):
    from django.core import signing

    try:
        pk = int(signing.Signer(salt="reports.slack-photo").unsign(token))
    except (signing.BadSignature, ValueError):
        return None
    photo = ReportPhoto.objects.select_related("report").filter(pk=pk).first()
    if photo is None or not photo.file_name or photo.hidden_at:
        return None
    if not report_viewable(photo.report) or photo_config.get()["slack_photos"] != "post":
        return None
    return photo


def slack_photos(report):
    """Uploaded photos that go in the report's Slack post (Config → Photos)."""
    if photo_config.get()["slack_photos"] != "post" or not report_viewable(report):
        return []
    return [p for p in report.photos.all() if p.file_name and p.hidden_at is None][:10]


# --- processing -----------------------------------------------------------------------------
@dataclass
class Processed:
    main: bytes
    thumb: bytes
    width: int
    height: int
    taken_at: datetime | None
    taken_location: tuple | None  # (lat, lon)
    original: bytes | None
    original_type: str


def _rational(value):
    try:
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _gps(exif):
    try:
        gps = exif.get_ifd(0x8825)
    except Exception:  # noqa: BLE001
        return None
    if not gps or 2 not in gps or 4 not in gps:
        return None

    def degrees(parts, ref):
        try:
            d, m, s = (_rational(x) for x in parts)
        except (TypeError, ValueError):
            return None
        if None in (d, m, s):
            return None
        value = d + m / 60 + s / 3600
        return -value if str(ref).upper() in ("S", "W") else value

    lat, lon = degrees(gps[2], gps.get(1, "N")), degrees(gps[4], gps.get(3, "E"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if lat == 0 and lon == 0:
        return None
    return (lat, lon)


def _taken_at(exif, zone):
    try:
        sub = exif.get_ifd(0x8769)
    except Exception:  # noqa: BLE001
        return None
    text = sub.get(36867) or exif.get(306)  # DateTimeOriginal, else DateTime
    return exif_time(text, sub.get(36881), zone)  # OffsetTimeOriginal, "-05:00"


def exif_time(text, offset, zone):
    """'2026:12:04 19:31:05' (+ '-06:00') as an aware datetime; no offset: the report's
    zone."""
    from zoneinfo import ZoneInfo

    if not text:
        return None
    try:
        naive = datetime.strptime(str(text).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    offset = str(offset or "").strip("\x00 ")
    if len(offset) == 6 and offset[0] in "+-":
        try:
            sign = -1 if offset[0] == "-" else 1
            delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[4:6])) * sign
            return naive.replace(tzinfo=dt_timezone(delta))
        except ValueError:
            pass
    try:
        return naive.replace(tzinfo=ZoneInfo(zone or "UTC"))
    except (KeyError, ValueError):
        return naive.replace(tzinfo=UTC)


def _jpeg(img, quality, icc):
    out = io.BytesIO()
    options = {"quality": quality, "optimize": True, "progressive": True}
    if icc:
        options["icc_profile"] = icc
    img.save(out, "JPEG", **options)
    return out.getvalue()


def process(data, max_px, keep_original=False, zone=""):
    from PIL import Image, ImageOps, UnidentifiedImageError

    if not data:
        raise PhotoError("The file is empty.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            img = Image.open(io.BytesIO(data))
            fmt = img.format
            if fmt not in FORMATS:
                raise PhotoError("Send a JPEG, PNG, WebP or GIF image.")
            if img.width * img.height > MAX_PIXELS:
                raise PhotoError("That image is too large.")
            img.load()
        except PhotoError:
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise PhotoError("That file isn't an image this site can read.") from exc
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise PhotoError("That image is too large.") from exc
    exif = img.getexif()
    taken_location = _gps(exif)
    taken_at = _taken_at(exif, zone)
    icc = img.info.get("icc_profile")
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P", "PA"):
        rgba = img.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        img = flat
    elif img.mode != "RGB":
        img = img.convert("RGB")
    if max_px and max(img.size) > max_px:
        img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
    main = _jpeg(img, 85 if max_px else 92, icc)
    thumb = img.copy()
    thumb.thumbnail((THUMB_PX, THUMB_PX), Image.Resampling.LANCZOS)
    types = {"JPEG": "image/jpeg", "MPO": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
    return Processed(
        main=main,
        thumb=_jpeg(thumb, 78, icc),
        width=img.width,
        height=img.height,
        taken_at=taken_at,
        taken_location=taken_location,
        original=data if keep_original else None,
        original_type=types.get(fmt, "image/gif") if keep_original else "",
    )


def _store(report, processed, cfg):
    """Save the files; returns the ReportPhoto fields that point at them."""
    backend = cfg["storage"]
    if backend == "s3" and not photo_config.s3_ready(cfg):
        raise PhotoError("Photo storage isn't set up yet; ask an administrator.")
    store = storage(backend)
    now = timezone.now()
    stem = f"{now:%Y/%m}/{report.public_id}/{uuid.uuid4().hex}"
    saved = []
    try:
        saved.append(store.save(f"{stem}.jpg", ContentFile(processed.main)))
        saved.append(store.save(f"{stem}_t.jpg", ContentFile(processed.thumb)))
        original = ""
        if processed.original is not None:
            ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(
                processed.original_type, "jpg"
            )
            original = store.save(f"{stem}_original.{ext}", ContentFile(processed.original))
            saved.append(original)
    except Exception as exc:
        _delete_files(backend, saved)
        log.exception("Saving a photo to %s storage failed", backend)
        raise PhotoError("Couldn't save the photo; try again.") from exc
    fields = {
        "storage": backend,
        "file_name": saved[0],
        "thumb_name": saved[1],
        "original_name": original,
        "original_type": processed.original_type,
        "width": processed.width,
        "height": processed.height,
        "size_bytes": len(processed.main),
        "taken_at": processed.taken_at,
        "taken_location": None,
    }
    if processed.taken_location:
        from django.contrib.gis.geos import Point

        lat, lon = processed.taken_location
        fields["taken_location"] = Point(lon, lat, srid=4326)
    return fields


def client_meta(meta, zone):
    """The time and place the device read from a photo before shrinking it (which drops
    the file's metadata): ({"at", "offset", "lat", "lon"}) -> (datetime | None,
    (lat, lon) | None). Same trust as the file's own metadata: the sender's word."""
    if not isinstance(meta, dict):
        return None, None
    taken = exif_time(str(meta.get("at") or "")[:19], str(meta.get("offset") or "")[:6], zone)
    place = None
    try:
        lat, lon = float(meta.get("lat")), float(meta.get("lon"))
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0.0, 0.0):
            place = (lat, lon)
    except (TypeError, ValueError):
        pass
    return taken, place


def prepare(report, data, cfg=None, meta=None):
    """Process and store one image for `report`; returns the ReportPhoto fields."""
    cfg = cfg or photo_config.get()
    processed = process(data, cfg["max_px"], cfg["keep_original"], report.observed_tz)
    if meta and processed.taken_at is None and processed.taken_location is None:
        processed.taken_at, processed.taken_location = client_meta(meta, report.observed_tz)
    return _store(report, processed, cfg)


def read_upload(upload, cfg=None):
    cfg = cfg or photo_config.get()
    limit = cfg["max_mb"] * MB
    if upload.size is not None and upload.size > limit:
        raise PhotoError(f"That photo is over {cfg['max_mb']} MB.")
    data = upload.read(limit + 1)
    if len(data) > limit:
        raise PhotoError(f"That photo is over {cfg['max_mb']} MB.")
    return data


# --- uploads ----------------------------------------------------------------------------------
def upload_count(report, exclude=()):
    return report.photos.filter(kind="upload").exclude(pk__in=list(exclude)).count()


def can_add(report, user, now=None):
    """(ok, why): the sender adds photos while they can edit the report, or for an hour
    after it arrived (photos queued on the device follow the report)."""
    from .editing import edit_status

    now = now or timezone.now()
    cfg = photo_config.get()
    if not cfg["enabled"]:
        return False, "Photos are turned off on this site."
    if not getattr(user, "is_authenticated", False) or report.submitted_by_id != user.pk:
        return False, "Only the person who sent a report can add photos to it."
    if report.rejected_at:
        return False, "This report was removed."
    if now < report.created_at + UPLOAD_GRACE:
        return True, ""
    status = edit_status(report, user, now)
    return status.ok, status.why


def add_upload(report, user, upload, client_key="", now=None, meta=None):
    """Store one photo the sender's device uploaded. Idempotent on client_key."""
    now = now or timezone.now()
    client_key = (client_key or "")[:80]
    if client_key:
        existing = report.photos.filter(client_key=client_key).first()
        if existing:
            return existing
    ok, why = can_add(report, user, now)
    if not ok:
        raise PermissionError(why)
    cfg = photo_config.get()
    if upload_count(report) >= cfg["max_photos"]:
        raise PhotoError(f"A report can have up to {cfg['max_photos']} photos.")
    fields = prepare(report, read_upload(upload, cfg), cfg, meta)
    try:
        with transaction.atomic():
            locked = SpotterReport.objects.select_for_update().get(pk=report.pk)
            if upload_count(locked) >= cfg["max_photos"]:
                raise PhotoError(f"A report can have up to {cfg['max_photos']} photos.")
            photo = ReportPhoto.objects.create(
                report=locked,
                kind="upload",
                sort=_next_sort(locked),
                client_key=client_key,
                added_at=now,
                added_by=user,
                **fields,
            )
            if locked.photo_status != "attached":
                locked.photo_status = "attached"
                locked.save(update_fields=["photo_status", "modified_at"])
    except IntegrityError:
        _delete_files(fields["storage"], [fields["file_name"], fields["thumb_name"]])
        return report.photos.get(client_key=client_key)
    except PhotoError:
        _delete_files(fields["storage"], [fields["file_name"], fields["thumb_name"]])
        raise
    return photo


def _next_sort(report):
    last = report.photos.order_by("-sort").values_list("sort", flat=True).first()
    return 0 if last is None else last + 1


def refresh_slack(report_id):
    from apps.slack.tasks import refresh_spotter_post

    transaction.on_commit(lambda: refresh_spotter_post.delay(report_id))


def photos_arrived(report_id):
    """The phone's last queued photo for a report is in: show them in Slack."""
    from apps.slack.tasks import relay_spotter_photos

    transaction.on_commit(lambda: relay_spotter_photos.delay(report_id))


# --- links -------------------------------------------------------------------------------------
def set_links(report, urls, user, now=None):
    """Make the report's photo links exactly `urls` (in order). Returns True if changed."""
    now = now or timezone.now()
    current = list(report.photos.filter(kind="link"))
    by_url = {p.link_url: p for p in current}
    changed = False
    for photo in current:
        if photo.link_url not in urls:
            photo.delete()  # its stored copy goes with it (photo_deleted)
            changed = True
    fetch = photo_config.get()["url_mode"] == "fetch"
    sort = _next_sort(report)
    for url in urls:
        if url in by_url:
            continue
        photo = ReportPhoto.objects.create(
            report=report,
            kind="link",
            link_url=url,
            sort=sort,
            added_at=now,
            added_by=user,
            fetch_status="pending" if fetch else "",
        )
        sort += 1
        changed = True
        if fetch:
            transaction.on_commit(lambda pk=photo.pk: _queue_fetch(pk))
    return changed


def _queue_fetch(photo_id):
    from .tasks import fetch_photo_link

    fetch_photo_link.delay(photo_id)


def _allowed_ip(text):
    try:
        ip = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def _check_url(url):
    import httpx

    try:
        parsed = httpx.URL(url)
    except Exception as exc:  # noqa: BLE001
        raise PhotoError("That isn't a usable link.") from exc
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise PhotoError("Only http(s) links can be copied.")
    if parsed.userinfo:
        raise PhotoError("Links with a user name or password can't be copied.")
    if parsed.port not in (None, 80, 443):
        raise PhotoError("Only links on the standard web ports can be copied.")
    try:
        infos = socket.getaddrinfo(parsed.host, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise PhotoError("That site couldn't be found.") from exc
    if not infos or not all(_allowed_ip(info[4][0]) for info in infos):
        raise PhotoError("That address isn't on the public internet.")


def safe_get(url, max_bytes, hops=3):
    """GET an image from the public internet: http(s), standard ports, public addresses
    only (checked before connecting and again on the connection actually made, and on every
    redirect), image content types, at most max_bytes."""
    import httpx

    from .geocode import _user_agent

    headers = {"User-Agent": _user_agent(), "Accept": "image/*"}
    from apps.core.safe_fetch import checked_transport

    transport = checked_transport(
        _allowed_ip, lambda: PhotoError("That address isn't on the public internet.")
    )
    with httpx.Client(
        timeout=FETCH_TIMEOUT, follow_redirects=False, headers=headers, transport=transport,
        trust_env=False,
    ) as client:  # fmt: skip
        for _ in range(hops + 1):
            _check_url(url)
            try:
                with client.stream("GET", url) as resp:
                    stream = resp.extensions.get("network_stream")
                    peer = stream.get_extra_info("server_addr") if stream is not None else None
                    if peer and not _allowed_ip(str(peer[0])):
                        raise PhotoError("That address isn't on the public internet.")
                    if resp.is_redirect:
                        url = urljoin(str(resp.url), resp.headers.get("location", ""))
                        continue
                    from apps.core.safe_fetch import record

                    record(resp, detail="photo link")
                    if resp.status_code != 200:
                        raise PhotoError(f"The site answered HTTP {resp.status_code}.")
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if not ctype.startswith("image/"):
                        raise PhotoError("That link isn't an image (it may be a web page).")
                    length = resp.headers.get("content-length", "")
                    if length.isdigit() and int(length) > max_bytes:
                        raise PhotoError("That image is too large to copy.")
                    data = bytearray()
                    for chunk in resp.iter_bytes():
                        data.extend(chunk)
                        if len(data) > max_bytes:
                            raise PhotoError("That image is too large to copy.")
                    return bytes(data)
            except httpx.HTTPError as exc:
                raise PhotoError("Couldn't download it.") from exc
    raise PhotoError("Too many redirects.")


def fetch_link(photo_id):
    """Store a copy of a linked image (Config → Photos: fetch). Returns the fetch status."""
    photo = ReportPhoto.objects.select_related("report").filter(pk=photo_id, kind="link").first()
    if photo is None or photo.file_name:
        return "skipped"
    cfg = photo_config.get()
    if cfg["url_mode"] != "fetch":
        ReportPhoto.objects.filter(pk=photo.pk).update(fetch_status="")
        return "off"
    try:
        data = safe_get(photo.link_url, cfg["max_mb"] * MB)
        fields = prepare(photo.report, data, cfg)
    except PhotoError as exc:
        ReportPhoto.objects.filter(pk=photo.pk).update(fetch_status="failed", fetch_error=str(exc))
        return "failed"
    updated = ReportPhoto.objects.filter(pk=photo.pk, file_name="").update(
        fetch_status="copied", fetch_error="", **fields
    )
    if not updated:  # removed meanwhile
        _delete_files(fields["storage"], [fields["file_name"], fields["thumb_name"]])
        return "gone"
    return "copied"


# --- access and serving ---------------------------------------------------------------------
def report_viewable(report):
    return report.moderation_status in ("published", "approved") and report.rejected_at is None


def sees_hidden(user):
    from . import access, moderation

    return access.can_see_casualties(user) or moderation.can_moderate(user)


def photos_for(report, user=None, share=False):
    """The photos someone may see, in order. Share-link viewers and ordinary users don't
    see hidden ones."""
    rows = list(report.photos.all())
    if share or user is None or not sees_hidden(user):
        rows = [p for p in rows if p.hidden_at is None]
    return rows


def can_view(user, photo):
    from . import access

    if not access.can_see_details(user):
        return False
    report = photo.report
    if report.submitted_by_id == user.pk:
        return True  # the sender's own photo, hidden or not
    if report.moderation_status not in ("published", "approved"):
        return False
    if report.rejected_at or photo.hidden_at:
        return sees_hidden(user)
    return True


def serve(photo, variant):
    """The image as a response: from this site, or a 5-minute link straight to S3."""
    from django.http import FileResponse, Http404, HttpResponseRedirect

    name = {
        "full": photo.file_name,
        "thumb": photo.thumb_name or photo.file_name,
        "original": photo.original_name,
    }.get(variant)
    if not name:
        raise Http404("No such image.")
    try:
        store = storage(photo.storage)
    except PhotoError as exc:
        raise Http404(str(exc)) from exc
    if photo.storage == "s3" and photo_config.get()["serve"] == "signed":
        response = HttpResponseRedirect(store.url(name))
        response["Cache-Control"] = "private, no-store"
        return response
    try:
        fh = store.open(name, "rb")
    except (FileNotFoundError, OSError) as exc:
        raise Http404("The image file is missing.") from exc
    ctype = photo.original_type if variant == "original" else "image/jpeg"
    response = FileResponse(fh, content_type=ctype or "application/octet-stream")
    response["Cache-Control"] = "private, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    if variant == "original":
        response["Content-Disposition"] = f'attachment; filename="report-photo-{photo.pk}"'
    return response


def hide(photo, by, reason=""):
    from . import moderation

    if not moderation.can_moderate(by):
        raise PermissionError("Only moderators can hide photos.")
    photo.hidden_at, photo.hidden_by = timezone.now(), by
    photo.hidden_reason = (reason or "Code of Conduct")[:300]
    forget_in_slack([photo.slack_file_id])
    photo.slack_file_id = ""
    photo.save(update_fields=["hidden_at", "hidden_by", "hidden_reason", "slack_file_id"])
    refresh_slack(photo.report_id)


def unhide(photo, by):
    from . import moderation

    if not moderation.can_moderate(by):
        raise PermissionError("Only moderators can unhide photos.")
    photo.hidden_at, photo.hidden_by, photo.hidden_reason = None, None, ""
    photo.save(update_fields=["hidden_at", "hidden_by", "hidden_reason"])
    refresh_slack(photo.report_id)


def summary(report, photos=None):
    """'2 photos, 1 link' or the no-photo answer, for edits, Slack and the log."""
    from .observations import PHOTO_STATUSES

    photos = list(report.photos.all()) if photos is None else photos
    uploads = sum(1 for p in photos if p.kind == "upload")
    links = [p for p in photos if p.kind == "link"]
    parts = []
    if uploads:
        parts.append(f"{uploads} photo" + ("s" if uploads != 1 else ""))
    if links:
        parts.append(f"{len(links)} link" + ("s" if len(links) != 1 else ""))
    if parts:
        return ", ".join(parts)
    if report.photo_status in ("slack", "on_request", "none"):
        return PHOTO_STATUSES[report.photo_status]
    return ""


# --- share links (FR-117) ---------------------------------------------------------------------
def _signature(nonce):
    from django.utils.crypto import salted_hmac

    # SHA-1 pinned: Django's default is moving to SHA-256, which would void every link
    # already handed out. HMAC-SHA1 is still sound for this.
    return salted_hmac("reports.share-link", nonce, algorithm="sha1").hexdigest()[:24]


def token(link):
    return f"{link.nonce}.{_signature(link.nonce)}"


def can_share(user, report):
    from . import access

    return access.can_see_details(user) and report_viewable(report)


def can_revoke(user, report):
    from . import moderation

    return bool(
        getattr(user, "is_authenticated", False)
        and (report.submitted_by_id == user.pk or moderation.can_moderate(user))
    )


def live_links(report, now=None):
    from django.db.models import Q

    now = now or timezone.now()
    return report.share_links.filter(revoked_at__isnull=True).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now)
    )


def share_link(report, user, now=None):
    """The person's live share link for the report, made if needed: (ShareLink, token)."""
    now = now or timezone.now()
    if not can_share(user, report):
        raise PermissionError("You can't share this report.")
    link = live_links(report, now).filter(created_by=user).order_by("-created_at").first()
    if link is None:
        days = photo_config.get()["share_days"]
        link = ShareLink.objects.create(
            report=report,
            nonce=secrets.token_urlsafe(16),
            created_at=now,
            created_by=user,
            expires_at=now + timedelta(days=days) if days else None,
        )
    return link, token(link)


def resolve(token_text, now=None):
    """The live ShareLink a token names, or None."""
    from django.db.models import F
    from django.utils.crypto import constant_time_compare

    now = now or timezone.now()
    nonce, _, signature = (token_text or "").partition(".")
    if not nonce or not constant_time_compare(signature, _signature(nonce)):
        return None
    link = (
        ShareLink.objects.select_related("report")
        .filter(nonce=nonce, revoked_at__isnull=True)
        .first()
    )
    if link is None or (link.expires_at and link.expires_at <= now):
        return None
    if not report_viewable(link.report):
        return None
    ShareLink.objects.filter(pk=link.pk).update(uses=F("uses") + 1, last_used_at=now)
    return link


def revoke_all(report, by, now=None):
    if not can_revoke(by, report):
        raise PermissionError("Only the sender, moderators and administrators can do that.")
    now = now or timezone.now()
    return live_links(report, now).update(revoked_at=now, revoked_by=by)
