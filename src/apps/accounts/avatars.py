"""Profile photos (FR-94, FR-95, FR-180; owner decisions 2026-12-15).

A person's photo comes from one of:

- **upload**: a photo they upload on their profile;
- **slack** / **google**: the photo their Slack or Google sign-in carries, copied when they
  sign in with that provider (and when an administrator asks for a refresh).

Every photo is re-encoded as a square JPEG (cropped to fit, never stretched) without its
metadata, and kept in our own storage (MEDIA_ROOT/avatars): pages never load images from
Slack or Google, and a photo still shows when the person changes theirs there (until their
next sign-in refreshes it).

Which one shows: the person's choice (Profile → Profile photo), else **automatic**: their
upload, then the sign-in photos in the order Config → Accounts sets. Administrators can turn
uploads off and choose which sign-in photos are used. With none, pages show the person's
initials. Who sees the photo is the "Profile photo" line of Who sees my profile
(apps.accounts.sharing), so a suspended or deactivated account's photo isn't shown to others.
"""

import io
import logging
import re
import uuid
import warnings

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction

from apps.core.models import SiteSetting

log = logging.getLogger(__name__)

KEY = "accounts.avatars"
MB = 1024 * 1024
SIZE_PX = 256
MAX_PIXELS = 80_000_000
FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "GIF"}
SIGNIN_SOURCES = ("slack", "google")
SOURCE_LABELS = {"upload": "Uploaded photo", "slack": "Slack", "google": "Google"}
ORDERS = {
    "slack,google": "Slack, then Google",
    "google,slack": "Google, then Slack",
    "slack": "Slack only",
    "google": "Google only",
    "": "Don't use sign-in photos",
}
CHOICES = [
    ("auto", "Automatic"),
    ("upload", "My uploaded photo"),
    ("slack", "My Slack photo"),
    ("google", "My Google photo"),
    ("none", "No photo (show my initials)"),
]
MAX_MB = (1, 20)
DEFAULTS = {"uploads": True, "order": "slack,google", "max_mb": 5}


class AvatarError(Exception):
    pass


# --- settings (Config → Accounts → Profile photos) -----------------------------------------
def get_config():
    row = SiteSetting.objects.filter(key=KEY).first()
    saved = row.value if row and isinstance(row.value, dict) else {}
    out = dict(DEFAULTS)
    out["uploads"] = bool(saved.get("uploads", DEFAULTS["uploads"]))
    if saved.get("order") in ORDERS:
        out["order"] = saved["order"]
    try:
        out["max_mb"] = max(MAX_MB[0], min(int(saved.get("max_mb", DEFAULTS["max_mb"])), MAX_MB[1]))
    except (TypeError, ValueError):
        pass
    return out


def save_config(values, by=None):
    current = get_config()
    current.update({k: v for k, v in values.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": current, "updated_by": by})
    return get_config()


def signin_order(cfg=None):
    cfg = cfg or get_config()
    return [s for s in cfg["order"].split(",") if s in SIGNIN_SOURCES]


# --- storage -------------------------------------------------------------------------------
_store = None


def storage():
    global _store
    if _store is None:
        from django.core.files.storage import storages as configured

        backend = type(configured["default"])
        _store = backend(location=str(settings.MEDIA_ROOT / "avatars"), base_url=None)
    return _store


def _delete_file(name):
    if name:
        try:
            storage().delete(name)
        except Exception:  # noqa: BLE001
            log.warning("Couldn't delete avatar file %s", name)


def avatar_deleted(sender, instance, **kwargs):
    """post_delete: the file goes too, once the deletion is committed."""
    name = instance.file_name
    transaction.on_commit(lambda: _delete_file(name))


def read_bytes(avatar):
    with storage().open(avatar.file_name, "rb") as fh:
        return fh.read()


# --- processing ----------------------------------------------------------------------------
def square_jpeg(data):
    """Any image as a SIZE_PX square JPEG: turned upright, cropped to a centred square
    (not stretched), transparency on white, no metadata."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if not data:
        raise AvatarError("The file is empty.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            img = Image.open(io.BytesIO(data))
            if img.format not in FORMATS:
                raise AvatarError("Send a JPEG, PNG, WebP or GIF image.")
            if img.width * img.height > MAX_PIXELS:
                raise AvatarError("That image is too large.")
            img.load()
        except AvatarError:
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise AvatarError("That file isn't an image this site can read.") from exc
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise AvatarError("That image is too large.") from exc
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P", "PA"):
        rgba = img.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        img = flat
    elif img.mode != "RGB":
        img = img.convert("RGB")
    side = min(SIZE_PX, img.width, img.height)
    img = ImageOps.fit(img, (side, side), Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


def _put(user, source, data, source_url=""):
    """Store a processed photo as the person's photo from `source`, replacing the old one."""
    from .models import Avatar

    jpeg = square_jpeg(data)
    name = storage().save(f"{user.pk}/{source}-{uuid.uuid4().hex}.jpg", ContentFile(jpeg))
    old = Avatar.objects.filter(user=user, source=source).first()
    try:
        with transaction.atomic():
            avatar, _ = Avatar.objects.update_or_create(
                user=user,
                source=source,
                defaults={
                    "file_name": name,
                    "source_url": source_url[:1000],
                    "size_bytes": len(jpeg),
                },
            )
    except Exception:
        _delete_file(name)
        raise
    if old and old.file_name != name:
        old_name = old.file_name
        transaction.on_commit(lambda: _delete_file(old_name))
    return avatar


def remove(user, source):
    from .models import Avatar

    for avatar in Avatar.objects.filter(user=user, source=source):
        avatar.delete()


# --- uploads -------------------------------------------------------------------------------
def upload(user, upload_file, cfg=None):
    cfg = cfg or get_config()
    if not cfg["uploads"]:
        raise AvatarError("Uploading a photo is turned off on this site.")
    limit = cfg["max_mb"] * MB
    if upload_file.size is not None and upload_file.size > limit:
        raise AvatarError(f"That photo is over {cfg['max_mb']} MB.")
    data = upload_file.read(limit + 1)
    if len(data) > limit:
        raise AvatarError(f"That photo is over {cfg['max_mb']} MB.")
    return _put(user, "upload", data)


# --- sign-in photos ------------------------------------------------------------------------
# Slack's stand-in when someone hasn't set a photo (a coloured blob or a Gravatar fallback).
_SLACK_DEFAULT = re.compile(r"(/img/avatars/ava_|gravatar\.com/)", re.I)
_GOOGLE_SIZE = re.compile(r"=s\d+(-c)?$")


def signin_photo_url(provider, extra_data):
    """The photo link a sign-in carries, at a useful size ("" when there's none)."""
    data = extra_data if isinstance(extra_data, dict) else {}
    if provider == "slack":
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        for url in (
            data.get("https://slack.com/user_image_512"),
            data.get("https://slack.com/user_image_192"),
            data.get("picture"),
            user.get("image_512"),
            user.get("image_192"),
        ):
            if isinstance(url, str) and url.startswith("https://"):
                return "" if _SLACK_DEFAULT.search(url) else url
        return ""
    if provider == "google":
        url = data.get("picture")
        if isinstance(url, str) and url.startswith("https://"):
            return _GOOGLE_SIZE.sub("=s512-c", url) if _GOOGLE_SIZE.search(url) else url
    return ""


def refresh_signin(user_id, provider, force=False):
    """Copy the photo from the person's linked `provider` account. Returns what happened:
    "off", "none" (no photo there, any old copy removed), "same", "copied" or "failed"."""
    from allauth.socialaccount.models import SocialAccount

    from apps.reports.photos import PhotoError, safe_get

    from .models import Avatar, User

    if provider not in signin_order():
        return "off"
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return "none"
    account = SocialAccount.objects.filter(user=user, provider=provider).order_by("-pk").first()
    url = signin_photo_url(provider, account.extra_data if account else {})
    current = Avatar.objects.filter(user=user, source=provider).first()
    if not url:
        if current:
            current.delete()
        return "none"
    if current and current.source_url == url[:1000] and not force:
        return "same"
    try:
        data = safe_get(url, get_config()["max_mb"] * MB)
        _put(user, provider, data, url)
    except (PhotoError, AvatarError) as exc:
        log.info("Couldn't copy the %s photo for user %s: %s", provider, user_id, exc)
        return "failed"
    return "copied"


def queue_refresh(user, provider):
    """After a sign-in or a newly linked account: fetch the photo in the background."""
    if not (user and user.pk) or provider not in SIGNIN_SOURCES:
        return
    from .tasks import refresh_signin_photo

    user_id = user.pk
    transaction.on_commit(lambda: refresh_signin_photo.delay(user_id, provider))


def refresh_everyone():
    """Config → Accounts: fetch every linked account's sign-in photo now. Returns a count."""
    from allauth.socialaccount.models import SocialAccount

    from .tasks import refresh_signin_photo

    order = signin_order()
    pairs = set(SocialAccount.objects.filter(provider__in=order).values_list("user_id", "provider"))
    for user_id, provider in pairs:
        refresh_signin_photo.delay(user_id, provider, True)
    return len(pairs)


# --- which photo shows ---------------------------------------------------------------------
def pick(user, cfg=None):
    """The Avatar shown for `user`, or None (initials). Uses user.avatars (prefetch it for
    lists)."""
    if user is None or not getattr(user, "pk", None):
        return None
    choice = getattr(user, "avatar_choice", "auto")
    if choice == "none":
        return None
    cfg = cfg or get_config()
    have = {a.source: a for a in user.avatars.all()}
    allowed = (["upload"] if cfg["uploads"] else []) + signin_order(cfg)
    if choice in allowed and choice in have:
        return have[choice]
    for source in allowed:  # automatic, or the chosen one isn't there (any more)
        if source in have:
            return have[source]
    return None


def initials(user):
    first = (user.first_name or "").strip()[:1]
    last = (user.last_name or "").strip()[:1]
    text = (first + last) or (user.callsign or user.username or "?")[:2]
    return text.upper()


def hue(user):
    """A stable colour for the initials circle."""
    return (user.pk * 47) % 360 if user and user.pk else 210


# --- photos on maps (owner request 2026-12-15) ---------------------------------------------
def url_for(user, avatar):
    from django.urls import reverse

    return f"{reverse('person-photo', args=[user.pk])}?v={avatar.version}"


def map_photos(viewer, users):
    """{user id: photo URL} for the people in `users` whose photo `viewer` may see (the
    Profile photo line of Who sees my profile; always their own). Used for location icons."""
    from . import sharing

    users = [u for u in users if u is not None and u.pk]
    if not users or viewer is None or not viewer.is_authenticated:
        return {}
    from django.db.models import prefetch_related_objects

    prefetch_related_objects(users, "avatars")
    cfg = get_config()
    ctx = sharing.Viewer(viewer)
    out = {}
    for user in users:
        if user.pk != viewer.pk and (not user.is_approved or "photo" not in ctx.visible(user)):
            continue
        avatar = pick(user, cfg)
        if avatar is not None:
            out[user.pk] = url_for(user, avatar)
    return out
