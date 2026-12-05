"""Photo settings an administrator sets in Config → Photos (owner decisions 2026-12-04):
where uploaded photos are stored (this server's disk or S3-compatible storage), how they're
processed, what happens to photo links, and how long share links last (FR-56, FR-105,
FR-117). Stored in core_site_setting; the S3 secret key is encrypted (apps.core.crypto)."""

from apps.core.models import SiteSetting

KEY = "reports.photos"

STORAGES = {
    "local": "This server's disk (the media volume)",
    "s3": "S3-compatible storage (AWS S3, MinIO, Backblaze B2, Wasabi, …)",
}
SERVE = {
    "proxy": "Through this site (works with any bucket, including a private network one)",
    "signed": "Straight from storage, with a link that works for 5 minutes",
}
ADDRESSING = {
    "auto": "Automatic",
    "path": "Path style (most MinIO setups)",
    "virtual": "Virtual-hosted style (AWS)",
}
MAX_PX = {
    1600: "1600 px on the long side",
    2048: "2048 px",
    2560: "2560 px (recommended)",
    4096: "4096 px",
    0: "Full size: don't shrink",
}
MAX_MB = {5: "5 MB", 10: "10 MB", 15: "15 MB", 25: "25 MB", 40: "40 MB"}
MAX_PHOTOS = {n: str(n) for n in (1, 2, 3, 4, 5, 8, 10)}
URL_MODES = {
    "link": "Show them as links only: the server never opens them (recommended)",
    "fetch": "Also store a copy of each image, so it survives if the original is taken down",
}
SHARE_DAYS = {7: "7 days", 30: "30 days", 90: "90 days", 0: "Never: until someone revokes it"}
SLACK_PHOTOS = {
    "post": "Post them with the report (recommended)",
    "count": "Only say how many there are; people sign in to see them",
}

DEFAULTS = {
    "enabled": True,
    "storage": "local",
    "s3_bucket": "",
    "s3_region": "",
    "s3_endpoint": "",
    "s3_prefix": "storm-photos",
    "s3_addressing": "auto",
    "s3_access_key": "",
    "s3_secret_encrypted": "",
    "serve": "proxy",
    "max_px": 2560,
    "keep_original": False,
    "max_mb": 15,
    "max_photos": 5,
    "url_mode": "link",
    "share_days": 30,
    "slack_photos": "post",
}
CHOICES = {
    "storage": STORAGES,
    "serve": SERVE,
    "s3_addressing": ADDRESSING,
    "max_px": MAX_PX,
    "max_mb": MAX_MB,
    "max_photos": MAX_PHOTOS,
    "url_mode": URL_MODES,
    "share_days": SHARE_DAYS,
    "slack_photos": SLACK_PHOTOS,
}
MAX_LINKS = 5  # FR-56


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    for key, choices in CHOICES.items():
        if value[key] not in choices:
            value[key] = DEFAULTS[key]
    return value


def save(by=None, s3_secret=None, **changes):
    """Change the given settings; the rest keep their values. `s3_secret`: a new secret key
    (encrypted here); None keeps the stored one, "" clears it."""
    from apps.core.crypto import encrypt

    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS and k != "s3_secret_encrypted"})
    if s3_secret is not None:
        value["s3_secret_encrypted"] = encrypt(s3_secret) if s3_secret else ""
    SiteSetting.objects.update_or_create(
        key=KEY, defaults={"value": value, "is_secret": True, "updated_by": by}
    )
    from . import photos

    photos.forget_storages()
    return value


def s3_ready(cfg=None):
    cfg = cfg or get()
    return bool(cfg["s3_bucket"] and cfg["s3_access_key"] and cfg["s3_secret_encrypted"])


def client_settings(cfg=None):
    """What the report form needs to know."""
    cfg = cfg or get()
    return {
        "enabled": cfg["enabled"],
        "maxPx": cfg["max_px"],
        "maxMb": cfg["max_mb"],
        "maxPhotos": cfg["max_photos"],
        "maxLinks": MAX_LINKS,
    }
