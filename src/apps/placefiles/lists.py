"""Place lists (FR-90, FR-91, FR-181, FR-182; owner request 2026-12-16): a person's own lists of
named places (points or areas) with comments and an emoji or small icon, drawn on their map.

- Private: a list is seen only by its owner (and by administrators reviewing it). Never in
  reports, exports or Slack, like Home / Work.
- Public: the owner can ask the administrators to make a list public. Approved, the site owns
  it (owner null): everyone can turn it on in Layers and only administrators change it; the
  person stays credited as the submitter, and the icons it uses become public too.
- Icons: a person picks from their own uploads and the public ones (owner decision
  2026-12-16); an upload stays private until a list using it is approved.
"""

import hashlib
import io
import logging
import unicodedata

from django.contrib.gis.geos import GEOSException, GEOSGeometry
from django.db import transaction
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from . import config
from .models import PlaceIcon, PlaceItem, PlaceList

logger = logging.getLogger(__name__)

ICON_SIZE = 64
ICON_UPLOAD_MAX = 256 * 1024
DEFAULT_COLOR = "#7cc4fa"
# A short set offered beside the emoji field (any emoji may be typed or pasted).
EMOJI_CHOICES = ["🏠", "🏥", "⛪", "🏫", "🚒", "🚓", "⛽", "📡", "🅿️", "⚠️", "🌊", "🌀", "🔌", "❤️"]
COLOR_CHOICES = [
    ("#7cc4fa", "Blue"), ("#34d399", "Green"), ("#fbbf24", "Amber"), ("#f87171", "Red"),
    ("#c084fc", "Purple"), ("#f472b6", "Pink"), ("#e5e7eb", "White"), ("#fb923c", "Orange"),
]  # fmt: skip


class ListProblem(ValueError):
    """Something the person can fix; the message is shown to them."""


# --- checking what people enter -------------------------------------------------------------


def clean_name(value, what="Name"):
    value = " ".join((value or "").split())[:100]
    if not value:
        raise ListProblem(f"{what} can't be empty.")
    return value


def clean_comments(value):
    value = (value or "").replace("\r\n", "\n").strip()
    if len(value) > 2000:
        raise ListProblem("Comments can be at most 2,000 characters.")
    return value


def clean_color(value):
    value = (value or "").strip().lower()
    return value if value in dict(COLOR_CHOICES) else DEFAULT_COLOR


_EMOJI_JOINERS = {"‍", "️", "︎", "⃣"}


def clean_emoji(value):
    """An emoji (or a few, or a ZWJ sequence such as 👨‍🚒), or "". Letters and text aren't
    allowed: the marker is a picture, the name says what it is."""
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) > 16:
        raise ListProblem("Use one emoji (or a short emoji sequence) for the icon.")
    keycap = "⃣" in value
    pictures = 0
    for ch in value:
        cat = unicodedata.category(ch)
        if ch in _EMOJI_JOINERS or 0xE0020 <= ord(ch) <= 0xE007F or 0x1F3FB <= ord(ch) <= 0x1F3FF:
            continue
        if cat == "So":
            pictures += 1
            continue
        if keycap and ch in "0123456789#*":
            pictures += 1
            continue
        raise ListProblem("The icon must be an emoji, not text.")
    if not pictures:
        raise ListProblem("The icon must be an emoji, not text.")
    return value


def clean_geom(data):
    """A GeoJSON Point or Polygon ({"type", "coordinates"}) → a GEOS geometry (SRID 4326)."""
    if not isinstance(data, dict) or data.get("type") not in ("Point", "Polygon"):
        raise ListProblem("A place is a point or an area.")
    coords = data.get("coordinates")
    try:
        if data["type"] == "Point":
            lon, lat = float(coords[0]), float(coords[1])
            _check_lonlat(lon, lat)
            return GEOSGeometry(f"POINT({lon} {lat})", srid=4326)
        ring = [(float(p[0]), float(p[1])) for p in coords[0]]
    except (TypeError, ValueError, IndexError, KeyError) as exc:
        raise ListProblem("That place's location couldn't be read.") from exc
    for lon, lat in ring:
        _check_lonlat(lon, lat)
    if ring and ring[0] != ring[-1]:
        ring.append(ring[0])
    if len(set(ring)) < 3:
        raise ListProblem("An area needs at least three corners.")
    if len(ring) - 1 > config.get()["area_points_max"]:
        raise ListProblem(f"An area can have at most {config.get()['area_points_max']} corners.")
    wkt = "POLYGON((" + ", ".join(f"{lon} {lat}" for lon, lat in ring) + "))"
    try:
        geom = GEOSGeometry(wkt, srid=4326)
    except (GEOSException, ValueError) as exc:
        raise ListProblem("That area couldn't be read.") from exc
    if not geom.valid:
        raise ListProblem("The area's edges cross each other. Draw it again, corner by corner.")
    return geom


def _check_lonlat(lon, lat):
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ListProblem("That location is off the map.")


# --- who sees what --------------------------------------------------------------------------


def _signed_in(user):
    return bool(getattr(user, "is_authenticated", False))


def visible(user):
    """Lists this viewer may draw: enabled public ones and their own."""
    public = Q(status=PlaceList.Status.PUBLIC, is_enabled=True)
    if _signed_in(user):
        return PlaceList.objects.filter(public | Q(owner=user))
    return PlaceList.objects.filter(public)


def own(user):
    return PlaceList.objects.filter(owner=user) if _signed_in(user) else PlaceList.objects.none()


def editable(user, pk):
    """A list this person may change, or None: their own, or (administrators) a public one."""
    if not _signed_in(user):
        return None
    lst = PlaceList.objects.filter(pk=pk).first()
    if lst is None:
        return None
    if lst.owner_id == user.pk:
        return lst
    if lst.is_public and user.is_active and user.is_staff:
        return lst
    return None


def catalog(user):
    """The map's place lists (embedded in the map config)."""
    rows = (
        visible(user)
        .annotate(n=Count("items"))
        .only("id", "name", "color", "owner_id", "status", "default_on", "sort")
    )
    return [
        {
            "id": lst.pk,
            "name": lst.name,
            "color": lst.color,
            "mine": lst.owner_id is not None,
            "public": lst.is_public,
            "defaultOn": lst.default_on,
            "count": lst.n,
            "url": reverse("place-list-data", args=[lst.pk]),
            "editUrl": reverse("place-list", args=[lst.pk]) if lst.owner_id else "",
        }
        for lst in rows
        if lst.n
    ]


def icons_for(user):
    """Icons this person may pick: their own uploads and the public ones."""
    if not _signed_in(user):
        return PlaceIcon.objects.filter(is_public=True)
    return PlaceIcon.objects.filter(Q(is_public=True) | Q(owner=user))


def can_see_icon(user, icon):
    if icon.is_public:
        return True
    return _signed_in(user) and (icon.owner_id == user.pk or (user.is_active and user.is_staff))


def icon_url(icon_id):
    """The icon's image: the public site's address, or the admin service's own copy."""
    from django.urls import NoReverseMatch

    try:
        return reverse("place-icon", args=[icon_id])
    except NoReverseMatch:
        return reverse("console:place-icon", args=[icon_id])


# --- what's drawn ---------------------------------------------------------------------------


def item_json(item):
    import json

    return {
        "id": item.pk,
        "name": item.name,
        "comments": item.comments,
        "emoji": item.emoji,
        "icon": item.icon_id,
        "iconUrl": icon_url(item.icon_id) if item.icon_id else "",
        "kind": "point" if item.geom.geom_type == "Point" else "area",
        "geometry": json.loads(item.geom.geojson),
    }


def geojson(lst):
    features = []
    for item in lst.items.all():
        d = item_json(item)
        features.append({
            "type": "Feature",
            "geometry": d.pop("geometry"),
            "properties": d,
        })  # fmt: skip
    return {
        "type": "FeatureCollection",
        "name": lst.name,
        "color": lst.color,
        "public": lst.is_public,
        "features": features,
    }


def export(lst):
    """The list as a GeoJSON download (plain properties, no site URLs)."""
    data = geojson(lst)
    for f in data["features"]:
        p = f["properties"]
        f["properties"] = {
            "name": p["name"],
            "comments": p["comments"],
            "emoji": p["emoji"],
        }
    return data


# --- changing lists -------------------------------------------------------------------------


def create_list(user, name, color=""):
    limit = config.get()["list_max"]
    if own(user).count() >= limit:
        raise ListProblem(
            f"You have the most lists allowed ({limit}). Remove one to add another."
            if limit
            else "Place lists are turned off on this site."
        )
    return PlaceList.objects.create(
        owner=user,
        name=clean_name(name, "The list's name"),
        color=clean_color(color),
        created_by=user,
        modified_by=user,
    )


def update_list(lst, by, name=None, color=None, in_alerts=None):
    if name is not None:
        lst.name = clean_name(name, "The list's name")
    if color is not None:
        lst.color = clean_color(color)
    if in_alerts is not None:
        lst.in_alerts = bool(in_alerts)
    lst.modified_by = by
    lst.save()
    return lst


def _icon_for_item(by, lst, icon_id):
    if not icon_id:
        return None
    try:
        icon = icons_for(by).get(pk=int(icon_id))
    except (PlaceIcon.DoesNotExist, ValueError, TypeError) as exc:
        raise ListProblem("That icon isn't available.") from exc
    # An administrator's own upload used in a public list is public from then on.
    if lst.is_public and not icon.is_public:
        icon.is_public = True
        icon.save(update_fields=["is_public"])
    return icon


def save_item(lst, by, data, item=None):
    """Add (item None) or change a place from the editor's fields:
    name, comments, emoji, icon (id), geometry (GeoJSON)."""
    if item is None and lst.items.count() >= config.get()["list_items_max"]:
        raise ListProblem(f"A list can hold at most {config.get()['list_items_max']} places.")
    name = clean_name(data.get("name"))
    comments = clean_comments(data.get("comments"))
    emoji = clean_emoji(data.get("emoji"))
    icon = None if emoji else _icon_for_item(by, lst, data.get("icon"))
    geom = clean_geom(data.get("geometry")) if (item is None or data.get("geometry")) else None
    with transaction.atomic():
        if item is None:
            top = lst.items.order_by("-sort").values_list("sort", flat=True).first()
            item = PlaceItem(list=lst, sort=(top or 0) + 1)
        item.name, item.comments, item.emoji, item.icon = name, comments, emoji, icon
        if geom is not None:
            item.geom = geom
        item.save()
        lst.modified_by = by
        lst.save(update_fields=["modified_at", "modified_by"])
    return item


def delete_item(lst, by, item):
    item.delete()
    lst.modified_by = by
    lst.save(update_fields=["modified_at", "modified_by"])


def add_icon(user, upload, name="", site=False):
    """Store an uploaded image as a small PNG icon (deduplicated per owner). site=True: an
    administrator adding it to the site library (public, owner null)."""
    from PIL import Image

    from .service import PlacefileProblem, encode_image

    if not site:
        limit = config.get()["icon_max"]
        if PlaceIcon.objects.filter(owner=user).count() >= limit:
            raise ListProblem(
                f"You've uploaded the most icons allowed ({limit}). Pick one you have instead."
                if limit
                else "Uploading icons is turned off on this site."
            )
    data = upload.read(ICON_UPLOAD_MAX + 1)
    if len(data) > ICON_UPLOAD_MAX:
        raise ListProblem("Icons can be at most 256 KB (they're shown at 64 × 64 or smaller).")
    try:
        png, _, _ = encode_image(data, black_transparent=False)
    except PlacefileProblem as exc:
        raise ListProblem(str(exc)) from exc
    image = Image.open(io.BytesIO(png))
    image.thumbnail((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    png = out.getvalue()
    digest = hashlib.sha256(png).hexdigest()
    owner = None if site else user
    found = PlaceIcon.objects.filter(owner=owner, sha256=digest).first()
    if found:
        return found
    label = " ".join((name or getattr(upload, "name", "") or "").rsplit(".", 1)[0].split())[:100]
    return PlaceIcon.objects.create(
        owner=owner,
        is_public=site,
        name=label,
        data=png,
        width=image.width,
        height=image.height,
        sha256=digest,
    )


def delete_icon(icon):
    if icon.items.exists():
        raise ListProblem("That icon is still used by a place. Change those places first.")
    icon.delete()


# --- asking for a list to be public (FR-181) -------------------------------------------------


def request_public(lst, by, note=""):
    if lst.is_public or lst.owner_id != by.pk:
        raise ListProblem("Only your own private lists can be offered.")
    if not lst.items.exists():
        raise ListProblem("Add some places to the list first.")
    lst.status = PlaceList.Status.REQUESTED
    lst.request_note = " ".join((note or "").split())[:500]
    lst.requested_at = timezone.now()
    lst.review_note = ""
    lst.modified_by = by
    lst.save()
    from .tasks import notify_list_request

    transaction.on_commit(lambda: notify_list_request.delay(lst.pk))
    return lst


def withdraw(lst, by):
    if lst.status != PlaceList.Status.REQUESTED or lst.owner_id != by.pk:
        raise ListProblem("That list isn't waiting for review.")
    lst.status = PlaceList.Status.PRIVATE
    lst.requested_at = None
    lst.modified_by = by
    lst.save()
    return lst


def approve(lst, by, default_on=False, sort=0, in_alerts=False):
    if lst.status != PlaceList.Status.REQUESTED:
        raise ListProblem("That list isn't waiting for review.")
    with transaction.atomic():
        lst.submitted_by_id = lst.owner_id
        lst.owner = None
        lst.status = PlaceList.Status.PUBLIC
        lst.default_on = bool(default_on)
        lst.in_alerts = bool(in_alerts)  # the administrators' choice now, not the owner's
        lst.sort = sort
        lst.is_enabled = True
        lst.review_note = ""
        lst.reviewed_by, lst.reviewed_at = by, timezone.now()
        lst.modified_by = by
        lst.save()
        PlaceIcon.objects.filter(items__list=lst, is_public=False).update(is_public=True)
    return lst


def decline(lst, by, note=""):
    if lst.status != PlaceList.Status.REQUESTED:
        raise ListProblem("That list isn't waiting for review.")
    lst.status = PlaceList.Status.PRIVATE
    lst.review_note = " ".join((note or "").split())[:500] or "Not made public."
    lst.reviewed_by, lst.reviewed_at = by, timezone.now()
    lst.requested_at = None
    lst.modified_by = by
    lst.save()
    return lst


def return_to_submitter(lst, by):
    """A public list back to the person who offered it, as their private list."""
    if not lst.is_public or not lst.submitted_by_id:
        raise ListProblem("Only a public list with a submitter can be returned.")
    lst.owner_id = lst.submitted_by_id
    lst.status = PlaceList.Status.PRIVATE
    lst.default_on = False
    lst.in_alerts = False
    lst.modified_by = by
    lst.save()
    return lst


def waiting_count():
    return PlaceList.objects.filter(status=PlaceList.Status.REQUESTED).count()


def forget_user(user):
    """Account removal: their own lists (private or waiting) and private icons go; lists made
    public stay (the submitter is cleared by SET_NULL), and their public icons stay as site
    icons."""
    PlaceList.objects.filter(owner=user).delete()
    PlaceIcon.objects.filter(owner=user, is_public=False).delete()
    PlaceIcon.objects.filter(owner=user, is_public=True).update(owner=None)
