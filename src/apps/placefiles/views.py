"""Placefiles on the public site: the map's list and data, icons and images, and a user's
own uploads (Places → My placefiles)."""

import hashlib
import io

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from . import config, service
from .models import Placefile, PlacefileAsset

UPLOAD_FILES_MAX = 20


def visible(user):
    """Placefiles this viewer may draw: the enabled site-wide ones and their own."""
    from django.db.models import Q

    mine = Q(owner=user) if getattr(user, "is_authenticated", False) else Q(pk__in=[])
    return Placefile.objects.filter(is_enabled=True).filter(Q(owner__isnull=True) | mine)


def catalog(user):
    """The map's Placefiles list (embedded in the map config)."""
    return [
        {
            "id": p.pk,
            "name": p.name,
            "mine": p.owner_id is not None,
            "refresh": p.refresh_seconds if p.kind == Placefile.Kind.URL else 0,
            "defaultOn": p.default_on,
            "url": reverse("placefile-data", args=[p.pk]),
        }
        for p in visible(user).only(
            "id", "name", "owner_id", "kind", "refresh_seconds", "default_on", "sort"
        )
    ]


def _get(request, pk):
    placefile = visible(request.user).filter(pk=pk).first()
    if placefile is None:
        raise Http404
    return placefile


def _etag(placefile, frame=None):
    stamp = f"{placefile.pk}:{placefile.fetched_at}:{placefile.modified_at}:{frame}"
    return '"' + hashlib.sha1(stamp.encode()).hexdigest()[:20] + '"'  # noqa: S324


@require_GET
def placefile_list(request):
    return JsonResponse({"placefiles": catalog(request.user)})


@require_GET
def placefile_data(request, pk):
    """The parsed items, with where to get each icon sheet and image."""
    from . import demand

    placefile = _get(request, pk)
    refresh_soon = False
    if placefile.kind == Placefile.Kind.URL:
        demand.mark(placefile.pk, placefile.refresh_seconds)
        # Idle until now (nobody had it on): fetch a fresh copy straight away; this viewer
        # gets the last copy now and the new one when the map asks again in a few seconds.
        if service.is_stale(placefile) and demand.claim_fetch(placefile.pk):
            from .tasks import fetch_placefile

            fetch_placefile.delay(placefile.pk)
            refresh_soon = True
    from django.utils import timezone

    from .parse import current_items

    items, frame = current_items((placefile.parsed or {}).get("items", []), timezone.now())
    etag = _etag(placefile, frame)
    if request.headers.get("If-None-Match") == etag:
        response = HttpResponse(status=304)
        if refresh_soon:
            response["X-Refresh-Soon"] = "5"
        return response
    parsed = placefile.parsed or {}
    have = set(placefile.assets.values_list("name", flat=True))
    names = parsed.get("assets", [])
    iconfiles = {
        number: {**f, "available": f.get("file") in have}
        for number, f in (parsed.get("iconfiles") or {}).items()
    }
    images = {
        name: reverse("placefile-image", args=[placefile.pk, names.index(name)])
        for name in names
        if name in have
    }
    response = JsonResponse(
        {
            "id": placefile.pk,
            "name": placefile.name,
            # Only what shows now: for a loop, its newest frame (not all of them).
            "items": items,
            "frame": frame.isoformat() if frame else None,
            "fonts": parsed.get("fonts", {}),
            "iconfiles": iconfiles,
            "images": images,
            "iconUrl": reverse("placefile-icon", args=[placefile.pk, 0, 0]),
            "updated": placefile.fetched_at.isoformat() if placefile.fetched_at else None,
        }
    )
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    if refresh_soon:
        response["X-Refresh-Soon"] = "5"
    return response


def _png(data, max_age=3600):
    response = HttpResponse(data, content_type="image/png")
    response["Cache-Control"] = f"private, max-age={max_age}"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_GET
def placefile_icon(request, pk, file_number, icon_number):
    """One icon, cut from its IconFile sheet (cells numbered from 1, left to right, top to
    bottom)."""
    from PIL import Image

    placefile = _get(request, pk)
    spec = ((placefile.parsed or {}).get("iconfiles") or {}).get(str(file_number))
    if not spec or icon_number < 1:
        raise Http404
    asset = PlacefileAsset.objects.filter(placefile=placefile, name=spec["file"]).first()
    if asset is None or spec["w"] < 1 or spec["h"] < 1:
        raise Http404
    sheet = Image.open(io.BytesIO(bytes(asset.data)))
    columns = max(1, sheet.width // spec["w"])
    index = icon_number - 1
    x, y = (index % columns) * spec["w"], (index // columns) * spec["h"]
    if y + spec["h"] > sheet.height:
        raise Http404
    out = io.BytesIO()
    sheet.crop((x, y, x + spec["w"], y + spec["h"])).save(out, format="PNG")
    return _png(out.getvalue())


@require_GET
def placefile_image(request, pk, index):
    placefile = _get(request, pk)
    names = (placefile.parsed or {}).get("assets", [])
    if not 0 <= index < len(names):
        raise Http404
    asset = PlacefileAsset.objects.filter(placefile=placefile, name=names[index]).first()
    if asset is None:
        raise Http404
    return _png(bytes(asset.data))


# --- Places → My placefiles ----------------------------------------------------------------


def read_upload(request):
    """(placefile text, {file name: bytes} of the other files) from an upload form."""
    upload = request.FILES.get("placefile")
    if upload is None:
        raise service.PlacefileProblem("Choose a placefile (.txt) to upload.")
    if upload.size > config.max_bytes():
        raise service.PlacefileProblem(f"The placefile is larger than {config.get()['max_mb']} MB.")
    text = upload.read().decode("utf-8", errors="replace")
    extras = request.FILES.getlist("assets")[:UPLOAD_FILES_MAX]
    files = {}
    for f in extras:
        if f.size > service.ASSET_MAX_BYTES:
            raise service.PlacefileProblem(f"{f.name} is larger than 1 MB.")
        files[f.name] = f.read()
    return text, files, upload.name


def mine_context(user):
    rows = []
    for p in Placefile.objects.filter(owner=user).prefetch_related("assets"):
        missing = service.missing_assets(p)
        rows.append(
            {
                "p": p,
                "remote": [n for n in missing if service.is_remote(n)],
                "missing": [n for n in missing if not service.is_remote(n)],
            }
        )
    return {"my_placefiles": rows, "placefile_limit": config.get()["user_max"]}


def _back():
    return redirect("places-placefiles")


@login_required
def places_placefiles(request):
    """Places → My placefiles: the person's own uploaded GR placefiles (was on the profile)."""
    from django.shortcuts import render

    from . import hub

    return render(
        request,
        "placefiles/places_placefiles.html",
        {**mine_context(request.user), **hub.tabs("placefiles")},
    )


@login_required
def places_gr(request):
    """Places → Placefiles for GR2Analyst: this person's links (was on the profile)."""
    from django.shortcuts import render

    from . import hub

    return render(
        request,
        "placefiles/places_gr.html",
        {**feed_context(request.user, request), **hub.tabs("gr")},
    )


@login_required
@require_POST
def mine_upload(request):
    try:
        text, files, file_name = read_upload(request)
        name = request.POST.get("name", "").strip()
        placefile, problems = service.create_upload(
            request.user, name, text, files, by=request.user
        )
    except service.PlacefileProblem as exc:
        messages.error(request, str(exc))
        return _back()
    if not placefile.name or placefile.name == "Placefile":
        placefile.name = file_name.rsplit(".", 1)[0][:200]
        placefile.save(update_fields=["name"])
    note = f"Added “{placefile.name}”: {placefile.item_count} item(s)"
    skipped = placefile.parsed.get("skipped", 0)
    if skipped:
        note += f", {skipped} line(s) not understood and skipped"
    messages.success(request, note + ".")
    for problem in problems:
        messages.warning(request, problem)
    return _back()


@login_required
@require_POST
def mine_change(request, pk):
    placefile = Placefile.objects.filter(owner=request.user, pk=pk).first()
    if placefile is None:
        raise Http404
    action = request.POST.get("action")
    if action == "delete":
        name = placefile.name
        placefile.delete()
        messages.success(request, f"Removed “{name}”.")
        return _back()
    if action == "files":
        files = {f.name: f.read() for f in request.FILES.getlist("assets")[:UPLOAD_FILES_MAX]}
        for problem in service.attach_files(placefile, files):
            messages.warning(request, problem)
        messages.success(request, "Files added.")
        return _back()
    name = request.POST.get("name", "").strip()[:200]
    if name:
        placefile.name = name
    placefile.is_enabled = bool(request.POST.get("is_enabled"))
    placefile.modified_by = request.user
    placefile.save(update_fields=["name", "is_enabled", "modified_by", "modified_at"])
    messages.success(request, "Saved.")
    return _back()


# --- The site's own data as GR placefiles (FR-79) -------------------------------------------

FEED_TOUCH_EVERY = 600  # seconds between last_used_at updates


def _feed_user(key):
    """The approved, active person this private link belongs to, or None."""
    from datetime import timedelta

    from django.utils import timezone

    from .models import FeedKey

    row = FeedKey.objects.select_related("user").filter(key=key).first() if key else None
    if row is None:
        return None
    user = row.user
    if not (user.is_active and user.is_approved):
        return None
    now = timezone.now()
    if row.last_used_at is None or now - row.last_used_at > timedelta(seconds=FEED_TOUCH_EVERY):
        FeedKey.objects.filter(pk=row.pk).update(last_used_at=now)
    return user


def _org_id(request):
    try:
        return int(request.GET.get("org", 0)) or None
    except ValueError:
        return None


def _list_id(request):
    try:
        return int(request.GET.get("list", 0)) or None
    except ValueError:
        return None


def _feed_response(request, topic, user, key=""):
    from apps.reports.config import get as report_config
    from apps.reports.config import user_time_zone
    from apps.reports.feed import REPORT_HOURS

    from . import feeds

    if topic == "places":
        list_id = _list_id(request)
    elif topic in ("organizations", "districts", "counties"):
        list_id = _org_id(request)  # one organization (?org=)
    else:
        list_id = None
    if topic == "places":
        # The person's own icon sheet (their icons may be private), at their private link.
        sheet = feeds.place_icon_sheet(user, list_id)
        icon_url = request.build_absolute_uri(
            reverse("gr-feed-place-icons", args=[key])
            + f"?v={hashlib.sha256(sheet).hexdigest()[:10]}"
            + (f"&list={list_id}" if list_id else "")
        )
    else:
        icon_url = request.build_absolute_uri(
            reverse("gr-feed-icons", args=[topic])
            + f"?v={hashlib.sha256(feeds.icon_sheet(topic)).hexdigest()[:10]}"
        )
    zone = user_time_zone(user) if user else report_config()["default_tz"]
    try:
        hours = int(request.GET.get("hours", 0))
    except ValueError:
        hours = 0
    extra = {}
    if topic == "people":
        extra = _people_params(request)
    body = feeds.build(
        topic, icon_url, zone, hours if hours in REPORT_HOURS else None, user=user,
        list_id=list_id, **extra,
    )  # fmt: skip
    response = HttpResponse(body, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "private, no-store" if user else "public, max-age=30"
    response["X-Robots-Tag"] = "noindex"
    return response


def _people_window(ok):
    if not ok:
        return None
    from apps.whereabouts.config import get

    return get()["window"]


def _people_params(request):
    """?show= (which people), and GR's own ?lat=&lon= (where the program is looking)."""
    from apps.whereabouts import resolve

    show = request.GET.get("show", "everyone")
    out = {"show": show if show in resolve.SHOWS else "everyone"}
    try:
        lat, lon = float(request.GET["lat"]), float(request.GET["lon"])
    except (KeyError, ValueError):
        return out
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        out.update(lat=lat, lon=lon)
    return out


@require_GET
def gr_feed(request, topic, key=""):
    """/gr/<key>/<topic>.txt (a person's private link) or /gr/<topic>.txt (the plain link,
    when Config allows it, for storm reports and repeaters only)."""
    settings_ = config.get()
    needs_key = {code: private for code, _, private in config.FEED_TOPICS}
    if topic not in settings_["feeds"]:
        raise Http404
    if key:
        user = _feed_user(key)
        if user is None:
            raise Http404
        if topic == "people":
            from apps.whereabouts.config import visible_to

            if not visible_to(user):
                raise Http404
    else:
        if settings_["feed_access"] != "open" or needs_key[topic]:
            raise Http404
        user = None
    return _feed_response(request, topic, user, key)


@require_GET
def gr_feed_place_icons(request, key):
    """The icon sheet of a person's place lists feed (their private link)."""
    from . import feeds

    if "places" not in config.get()["feeds"]:
        raise Http404
    user = _feed_user(key)
    if user is None:
        raise Http404
    response = HttpResponse(
        feeds.place_icon_sheet(user, _list_id(request)), content_type="image/png"
    )
    response["Cache-Control"] = "private, max-age=86400"
    return response


@require_GET
def gr_feed_icons(request, topic):
    from . import feeds

    if feeds.icon_colors(topic) is None:
        raise Http404
    response = HttpResponse(feeds.icon_sheet(topic), content_type="image/png")
    response["Cache-Control"] = "public, max-age=86400"
    return response


def feed_context(user, request=None):
    """Places → Placefiles for GR2Analyst: this person's links (when they have a key)."""
    from .models import FeedKey

    settings_ = config.get()
    row = FeedKey.objects.filter(user=user).first()
    from apps.whereabouts.config import visible_to as sees_people

    people_ok = sees_people(user)
    links = []
    for code, label, private in config.FEED_TOPICS:
        if code not in settings_["feeds"]:
            continue
        if code == "people" and not people_ok:
            continue
        path = reverse("gr-feed-key", args=[row.key, code]) if row else ""
        links.append({
            "code": code, "label": label, "private": private,
            "url": request.build_absolute_uri(path) if (row and request) else path,
        })  # fmt: skip
    # The place lists feed: also one link per list (own and public), for adding just one.
    place_links = []
    if row and "places" in settings_["feeds"]:
        from . import lists

        base = reverse("gr-feed-key", args=[row.key, "places"])
        for lst in lists.visible(user).order_by("status", "sort", "name"):
            url = f"{base}?list={lst.pk}"
            place_links.append({
                "name": lst.name, "public": lst.is_public,
                "url": request.build_absolute_uri(url) if request else url,
            })  # fmt: skip
    # Organizations, districts and counties: also one organization at a time (?org=).
    org_links = []
    topics = [t for t in ("organizations", "districts", "counties") if t in settings_["feeds"]]
    if row and topics:
        from apps.nets.districts import organizations_with_districts

        for org in organizations_with_districts():
            urls = []
            for t in topics:
                url = reverse("gr-feed-key", args=[row.key, t]) + f"?org={org.pk}"
                full = request.build_absolute_uri(url) if request else url
                urls.append({"topic": config.FEED_LABELS[t], "url": full})
            org_links.append({"name": org.name, "links": urls})
    # People positions: one link per group of people (?show=).
    people_links = []
    if row and people_ok and "people" in settings_["feeds"]:
        from apps.whereabouts.resolve import SHOWS

        base = reverse("gr-feed-key", args=[row.key, "people"])
        for show, label in SHOWS.items():
            url = f"{base}?show={show}"
            people_links.append({"name": label, "url": request.build_absolute_uri(url)
                                 if request else url})  # fmt: skip
    return {
        "feed_key": row,
        "feed_links": links,
        "people_links": people_links,
        "people_window": _people_window(people_ok),
        "feed_hours": settings_["feed_hours"],
        "place_links": place_links,
        "org_links": org_links,
    }


@login_required
@require_POST
def feed_key(request):
    """Make (or replace) this person's private placefile link."""
    import secrets

    from .models import FeedKey

    if not request.user.is_approved:
        raise Http404
    action = request.POST.get("action", "new")
    if action == "delete":
        FeedKey.objects.filter(user=request.user).delete()
        messages.success(request, "Your placefile links were turned off.")
    else:
        replaced = FeedKey.objects.filter(user=request.user).exists()
        FeedKey.objects.update_or_create(
            user=request.user, defaults={"key": secrets.token_urlsafe(32), "last_used_at": None}
        )
        messages.success(
            request,
            "New placefile links made: the old ones no longer work."
            if replaced
            else "Your placefile links are ready.",
        )
    return redirect("places-gr")
