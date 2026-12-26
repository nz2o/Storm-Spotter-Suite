"""Config → Map → FCC ULS Data (FR-24 to FR-26, FR-10): turning the FCC ULS sync on,
which states to geocode and how, the map layer, job monitoring, and fixing addresses."""

import csv
import io
import uuid

import redis
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.gis.geos import Point
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.core.models import ZipCentroid

from . import boundaries, config, coords, geocode, jobs, manual, problems, transfer, upload
from .models import AddressOverride, Geocode, License, Precision, Run, format_address
from .normalize import zip5
from .views import CLASSES


def _when(text):
    from datetime import datetime

    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def state_table(cfg):
    """Per chosen state: licenses, located, approximate, not found, left off, waiting."""
    query = License.objects.all()
    if not cfg["geocode_all"]:
        query = query.filter(state__in=cfg["states"])
    counts = {}
    for row in query.values("state", "precision").annotate(n=Count("usi")):
        counts.setdefault(row["state"], {})[row["precision"]] = row["n"]
    names = dict(config.US_STATES)
    out = []
    for code in sorted(counts):
        c = counts[code]
        out.append({
            "code": code,
            "name": names.get(code, code or "(none)"),
            "total": sum(c.values()),
            "located": c.get(Precision.ADDRESS, 0) + c.get(Precision.PINNED, 0),
            "approx": c.get(Precision.ZIP, 0),
            "none": c.get(Precision.NONE, 0),
            "hidden": c.get(Precision.HIDDEN, 0),
            "waiting": c.get(Precision.PENDING, 0),
        })  # fmt: skip
    return out


def _status(cfg):
    # Every count over the license table in one pass, and the cache's in another: the panel
    # refreshes every 10 s while a job runs, and these are the biggest tables.
    placed_q = Q(location__isnull=False)
    by_service = License.objects.values_list("service").annotate(
        n=Count("usi"),
        placed=Count("usi", filter=placed_q),
        areas=Count("usi", filter=placed_q & Q(area_county__isnull=False) & ~Q(area_county="")),
    )
    held, placed, placed_areas = {}, 0, 0
    for service, n, in_place, in_area in by_service:
        held[service] = n
        placed += in_place
        placed_areas += in_area
    cache = Geocode.objects.aggregate(
        total=Count("pk"), found=Count("pk", filter=Q(location__isnull=False))
    )
    kept = config.services(cfg)
    services = []
    for key, label in config.SERVICE_LABELS.items():
        st = config.service_state(key)
        full = _when(st.get("full_modified"))
        daily = _when(st.get("daily_modified"))
        services.append({
            "key": key,
            "label": label,
            "on": key in kept,
            "held": held.get(key, 0),
            "full_loaded_at": _when(st.get("full_loaded_at")),
            "full_modified": full,
            "daily_modified": daily if daily and full and daily > full else None,
        })  # fmt: skip
    last_areas = Run.objects.filter(kind=Run.Kind.AREAS).order_by("-started_at").first()
    running = jobs.running()
    marked = (
        Run.objects.filter(status=Run.Status.RUNNING).exclude(kind__in=jobs.SEPARATE_KINDS).exists()
    )
    from . import tiger

    tiger_running = jobs.running(jobs.TIGER_LOCK)
    tiger_marked = Run.objects.filter(status=Run.Status.RUNNING, kind=Run.Kind.TIGER).exists()
    return {
        "running": running,
        # A run still marked running with no lock held: its worker went away. Release tidies it.
        "stuck": marked and not running,
        "stopping": bool(jobs.stop_requested()),
        "areas_running": jobs.running(jobs.AREAS_LOCK),
        "areas_last": last_areas,
        "tiger": tiger.status() if tiger.installed() else None,
        "tiger_running": tiger_running,
        "tiger_stuck": tiger_marked and not tiger_running,
        "tiger_stopping": bool(jobs.stop_requested(jobs.TIGER_STOP)),
        "tiger_wanted": _tiger_wanted(cfg),
        "placed": placed,
        "placed_areas": placed_areas,
        "licenses": sum(held.values()),
        "services": [x for x in services if x["on"] or x["held"]],
        "loaded": any(x["full_loaded_at"] for x in services if x["on"]),
        "cache": cache["total"],
        "cache_found": cache["found"],
        "fixes": AddressOverride.objects.count(),
        "problems": problems.count(cfg) if cfg["enabled"] else 0,
        "runs": list(Run.objects.select_related("started_by").order_by("-started_at")[:30]),
        "zip_centres": ZipCentroid.objects.exists(),
    }


def _tiger_wanted(cfg):
    """The chosen states the TIGER data doesn't have yet (empty if it isn't installed)."""
    from . import tiger

    if not tiger.installed():
        return []
    have = tiger.loaded_states()
    states = config.STATE_CODES if cfg["geocode_all"] else cfg["states"]
    return [s for s in states if s not in have]


@staff_member_required
def page(request):
    cfg = config.get()
    return render(
        request,
        "console/uls.html",
        {
            "cfg": cfg,
            "office_states": config.office_states(),
            "status": _status(cfg),
            "states": state_table(cfg) if cfg["enabled"] else [],
            "us_states": config.US_STATES,
            "geocoder_choices": list(config.geocoder_choices().items()),
            "full_choices": list(config.FULL_EVERY.items()),
            "fetch_choices": list(config.FETCH.items()),
            "upload_chunk": upload.CHUNK,
            "service_labels": list(config.SERVICE_LABELS.items()),
            "retry_choices": list(config.RETRY_DAYS.items()),
            "expiring_choices": list(config.EXPIRING_DAYS.items()),
            "keyed": _keyed(cfg),
            "audience_choices": list(config.AUDIENCES.items()),
            "zoom_choices": list(config.MIN_ZOOM.items()),
            "grouping_choices": list(config.GROUPING.items()),
            "area_zoom_choices": list(config.AREA_ZOOMS.items()),
            "minutes_choices": list(config.GEOCODE_MINUTES.items()),
            "boundaries": boundaries.loaded(),
            "zip_centres": ZipCentroid.objects.count(),
            "nominatim_per_run": config.NOMINATIM_PER_RUN,
        },
    )


KEYED_INFO = {
    "geocodio": {
        "url": "https://www.geocod.io/",
        "about": "US addresses, rooftop-level from county and state address points; free for "
        "2,500 lookups a day, and its terms let you keep the results.",
    },
    "geoapify": {
        "url": "https://www.geoapify.com/",
        "about": "OpenStreetMap plus other address data; free for 3,000 lookups a day for "
        "commercial use too, with credit: the map's operator pop-ups say \"Powered by "
        'Geoapify" for addresses it found.',
    },
}


def _keyed(cfg):
    """The keyed geocoders' rows for Config: key set, daily limit choices, left today."""
    out = []
    for name, choices in config.KEYED.items():
        is_set = bool(config.api_key(name))
        try:
            remaining = manual.left(name, cfg) if is_set else None
        except redis.RedisError:  # Redis unreachable: the page still shows
            remaining = None
        out.append({"name": name, "label": manual.LABELS[name], "set": is_set,
                    "daily": cfg[f"{name}_daily"], "choices": list(choices.items()),
                    "left": remaining, **KEYED_INFO[name]})  # fmt: skip
    return out


def _lookup_choices(cfg):
    try:
        return manual.providers(cfg)
    except redis.RedisError:  # Redis unreachable (Geocodio's count): the page still shows
        return []


@staff_member_required
def status_panel(request):
    """The job panel alone, refreshed while a job runs."""
    cfg = config.get()
    return render(request, "console/_uls_jobs.html", {"cfg": cfg, "status": _status(cfg)})


@staff_member_required
@require_POST
def save(request):
    post = request.POST
    before = config.get()

    def pick(name, choices, cast=str):
        try:
            value = cast(post.get(name, ""))
        except ValueError:
            return before[name]
        return value if value in choices else before[name]

    states = [s for s in post.getlist("states") if s in config.STATE_CODES]
    amateur, gmrs = post.get("amateur") == "on", post.get("gmrs") == "on"
    if not (amateur or gmrs):
        messages.error(request, "Choose amateur, GMRS or both.")
        return redirect(reverse("console:uls") + "#sync")
    cfg = config.save(
        by=request.user,
        enabled=post.get("enabled") == "on",
        amateur=amateur,
        gmrs=gmrs,
        states=states,
        geocode_all=post.get("geocode_all") == "on",
        geocoders=pick("geocoders", config.geocoder_choices()),
        daily=post.get("daily") == "on",
        fetch=pick("fetch", config.FETCH),
        full_every=pick("full_every", config.FULL_EVERY, int),
        retry_days=pick("retry_days", config.RETRY_DAYS, int),
        expiring_days=pick("expiring_days", config.EXPIRING_DAYS, int),
        geocodio_daily=pick("geocodio_daily", config.GEOCODIO_DAILY, int),
        geoapify_daily=pick("geoapify_daily", config.GEOAPIFY_DAILY, int),
        audience=pick("audience", config.AUDIENCES),
        min_zoom=pick("min_zoom", config.MIN_ZOOM, int),
        geocode_minutes=pick("geocode_minutes", config.GEOCODE_MINUTES, int),
        layer_default_on=post.get("layer_default_on") == "on",
        grouping=pick("grouping", config.GROUPING),
        zip_zoom=pick("zip_zoom", config.AREA_ZOOMS, int),
        marker_zoom=pick("marker_zoom", config.AREA_ZOOMS, int),
        show_approximate=post.get("show_approximate") == "on",
    )
    if before["geocoders"] == "off" and cfg["geocoders"] != "off":
        # ZIP centres only until now: look those addresses up properly.
        License.objects.filter(geocode_source="zip", precision=Precision.ZIP).update(
            geocode_due=timezone.now()
        )
    for name in config.KEYED:
        if post.get(f"{name}_clear") == "on":
            config.set_api_key(name, "", by=request.user)
        elif post.get(f"{name}_key", "").strip():
            config.set_api_key(name, post[f"{name}_key"].strip()[:200], by=request.user)
    problems.forget_count()
    messages.success(request, "Amateur operator settings saved.")
    if cfg["enabled"] and (
        not before["enabled"]
        or (gmrs and not before["gmrs"])
        or (amateur and not before["amateur"])
    ):
        messages.info(
            request,
            "The full FCC file loads within the hour (or use Run now → Full file).",
        )
    for key, label in config.SERVICE_LABELS.items():
        if before["enabled"] and before[key] and not (cfg["enabled"] and cfg[key]):
            messages.info(request, f"{label} licenses are removed at the next hourly run.")
    return redirect(reverse("console:uls"))


@staff_member_required
@require_POST
def run(request):
    from .tasks import run_now

    kind = request.POST.get("kind", "")
    if kind not in {"full", "daily", "geocode", "areas", "tiger", "tiger-reload"}:
        raise Http404
    if kind.startswith("tiger"):
        from . import tiger
        from .tasks import load_tiger

        if not tiger.installed():
            raise Http404
        if jobs.running(jobs.TIGER_LOCK):
            messages.error(request, "The TIGER data is loading already.")
        else:
            load_tiger.delay(request.user.pk, kind == "tiger-reload")
            messages.success(request, "Loading the TIGER data started in the background.")
        return redirect(reverse("console:uls") + "#tiger")
    if kind == "areas" and jobs.running(jobs.AREAS_LOCK):
        messages.error(request, "The boundaries are loading already.")
    elif kind != "areas" and jobs.running():
        messages.error(request, "A ULS job is already running; try again when it's finished.")
    else:
        if kind == "areas":
            from .tasks import load_areas

            load_areas.delay(request.user.pk)
        else:
            run_now.delay(kind, request.user.pk)
        labels = {
            "full": "Full file", "daily": "Daily changes", "geocode": "Geocoding",
            "areas": "Loading the county and ZIP code boundaries",
        }  # fmt: skip
        messages.success(request, f"{labels[kind]} started in the background.")
    return redirect(reverse("console:uls") + "#jobs")


@staff_member_required
@require_POST
def stop(request):
    """Stop the running job after the batch it's on (owner request 2026-12-17)."""
    if request.POST.get("job") == "tiger":
        if request.POST.get("release"):
            jobs.release(request.user, jobs.TIGER_LOCK)
            messages.success(request, "Released: the TIGER load's lock is freed.")
        else:
            jobs.request_stop(request.user, jobs.TIGER_STOP)
            messages.success(request, "Stopping: the TIGER load ends after the state it's on.")
        return redirect(reverse("console:uls") + "#tiger")
    if request.POST.get("release"):
        jobs.release(request.user)
        messages.success(request, "Released: the job's lock is freed and its run marked stopped.")
    else:
        jobs.request_stop(request.user)
        messages.success(
            request, "Stopping: the job ends after the batch it's on (usually within a minute)."
        )
    return redirect(reverse("console:uls") + "#jobs")


def _int_or(text, default=-1):
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


@staff_member_required
@require_POST
def upload_start(request):
    """Load a file by hand, step 1: its name, size, service and kind; returns a token."""
    post = request.POST
    try:
        token = upload.start(post.get("name", ""), _int_or(post.get("size")),
                             post.get("service", ""), post.get("kind") == "full",
                             request.user)  # fmt: skip
    except upload.UploadError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except redis.RedisError:
        return JsonResponse({"error": "Redis isn't reachable; try again."}, status=503)
    return JsonResponse({"token": token, "chunk": upload.CHUNK})


@staff_member_required
@require_POST
def upload_chunk(request, token):
    """Step 2, repeated: one piece of the file at its offset (a multipart file field, so
    Django spools it rather than holding it in memory)."""
    piece = request.FILES.get("piece")
    if piece is None or piece.size > upload.CHUNK:
        return JsonResponse({"error": "Each piece must be at most the chunk size."}, status=400)
    try:
        have = upload.add(token, _int_or(request.POST.get("offset")), piece.read())
    except upload.UploadError as exc:
        try:
            have = upload.received(token)
        except upload.UploadError:
            have = 0
        return JsonResponse({"error": str(exc), "have": have}, status=409)
    except redis.RedisError:
        return JsonResponse({"error": "Redis isn't reachable; try again."}, status=503)
    return JsonResponse({"have": have})


@staff_member_required
@require_POST
def upload_finish(request, token):
    """Step 3: check it's the right kind of ULS zip, then load it in the background."""
    from .tasks import load_file

    try:
        path, info = upload.finish(token)
    except upload.UploadError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    load_file.delay(str(path), info["service"], info["full"], request.user.pk, info["name"])
    busy = " It starts when the job running now finishes." if jobs.running() else ""
    messages.success(request, f"{info['name']} uploaded; loading it in the background.{busy}")
    return JsonResponse({"next": reverse("console:uls") + "#jobs"})


PER_PAGE = (50, 100, 200, 500)  # 500: as many as a bulk action takes
PER_PAGE_DEFAULT = 200


def _int(text, default):
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


def _pager(query, page, pages):
    """Links for Address problems' pages, keeping the filters and sort."""

    def url(n):
        q = query.copy()
        q["page"] = n
        return "?" + q.urlencode()

    nearby = sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)})
    links, last = [], 0
    for n in nearby:
        if n - last > 1:
            links.append({"gap": True})
        links.append({"n": n, "url": url(n), "current": n == page})
        last = n
    return {
        "page": page, "pages": pages, "links": links,
        "prev": url(page - 1) if page > 1 else "", "next": url(page + 1) if page < pages else "",
    }  # fmt: skip


@staff_member_required
def problems_page(request):
    cfg = config.get()
    state = request.GET.get("state", "")
    reason = request.GET.get("reason", "")
    search = request.GET.get("q", "")[:80]
    if request.GET.get("format") == "csv":
        from apps.reports.log import safe_cell

        found, _total = problems.rows(cfg, state, reason, search, limit=100000)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Address as filed", "Reason", "Licenses", "Callsigns"])
        for r in found:
            cells = [r["address"], r["reason_label"], r["n"], " ".join(r["calls"])]
            writer.writerow(map(safe_cell, cells))  # FCC filings are anyone's text
        response = HttpResponse(out.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="uls-address-problems.csv"'
        return response
    ignored = request.GET.get("ignored") == "1"
    sort = request.GET.get("sort", "address")
    if sort.lstrip("-") not in problems.SORTS:
        sort = "address"
    per = _int(request.GET.get("per"), PER_PAGE_DEFAULT)
    if per not in PER_PAGE:
        per = PER_PAGE_DEFAULT
    page = max(1, _int(request.GET.get("page"), 1))

    def fetch(page):
        return problems.rows(cfg, state, reason, search, ignored=ignored, sort=sort,
                             limit=per, offset=(page - 1) * per)  # fmt: skip

    found, total = fetch(page)
    pages = max(1, -(-total // per))
    if page > pages:  # past the end (fixes shortened the list): the last page
        page = pages
        found, total = fetch(page)
    pager = _pager(request.GET, page, pages)
    base_query = request.GET.copy()
    base_query.pop("sort", None)
    base_query.pop("page", None)  # a new sort starts at page 1
    columns = []
    for key, label in (("address", "Address as filed"), ("why", "Why"),
                       ("licenses", "Licenses"), ("zip", "ZIP"), ("city", "City"),
                       ("callsign", "Callsign")):  # fmt: skip
        current = sort.lstrip("-") == key
        flip = "" if current and sort.startswith("-") else "-" if current else ""
        q = base_query.copy()
        q["sort"] = flip + key
        arrow = (" ▼" if sort.startswith("-") else " ▲") if current else ""
        columns.append({"key": key, "label": label, "url": "?" + q.urlencode(), "arrow": arrow})
    return render(
        request,
        "console/uls_problems.html",
        {
            "cfg": cfg,
            "rows": found,
            "total": total,
            "state": state,
            "reason": reason,
            "q": search,
            "reasons": list(problems.REASONS.items()),
            "ignored": ignored,
            "sort": sort,
            "columns": {c["key"]: c for c in columns},
            "ignored_count": problems.count(cfg, ignored=True),
            "pager": pager,
            "per": per,
            "per_choices": PER_PAGE,
            "first_shown": (page - 1) * per + 1 if found else 0,
            "last_shown": (page - 1) * per + len(found),
            "here": request.get_full_path(),
            "state_options": [
                (code, name)
                for code, name in config.US_STATES
                if cfg["geocode_all"] or code in cfg["states"]
            ],
            "fixes": problems.overrides(),
            "lookup_choices": _lookup_choices(cfg),
            "all_fixes": AddressOverride.objects.count(),
            "policies": list(transfer.POLICIES.items()),
        },
    )


def _pin_point(post):
    """(lat, lon) for a pin: from the map click (lat/lon), else pasted coordinates."""
    try:
        lat, lon = float(post["lat"]), float(post["lon"])
    except (KeyError, ValueError):
        return coords.parse(post.get("coords", ""))
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def _parse_key(text):
    try:
        return uuid.UUID(str(text))
    except ValueError as exc:
        raise Http404 from exc


def _address_context(raw_key):
    licenses = list(License.objects.filter(raw_key=raw_key).order_by("callsign"))
    for lic in licenses:
        lic.class_label = "GMRS" if lic.service == "gmrs" else CLASSES.get(lic.operator_class, "")
    fix = AddressOverride.objects.filter(raw_key=raw_key).first()
    if not licenses and fix is None:
        raise Http404
    first = licenses[0] if licenses else None
    filed = (
        format_address(first.street, first.po_box, first.city, first.state, first.zip_code)
        if first
        else fix.address
    )
    centre = ZipCentroid.objects.filter(zip_code=zip5(first.zip_code)).first() if first else None
    here = next((x.location for x in licenses if x.location is not None), None)
    from apps.core import basemaps

    point = here or (centre.location if centre else None) or (fix.location if fix else None)
    return {
        "raw_key": raw_key,
        "licenses": licenses,
        "fix": fix,
        "filed": filed,
        "maps": first.maps_link if first else None,
        "first": first,
        "zip_centre": centre,
        "map": {
            "point": [point.y, point.x] if point else None,
            "precision": first.precision if first else "",
            "lookupUrl": reverse("console:uls-lookup"),
            "tileUrl": settings.MAP_TILE_URL,
            "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
            "tileUrlDark": settings.MAP_TILE_URL_DARK,
            "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK
            or settings.MAP_TILE_ATTRIBUTION,
            "basemaps": basemaps.for_map(),
        },
    }


@staff_member_required
def address(request, key):
    raw_key = _parse_key(key)
    if request.method == "POST":
        return _fix(request, raw_key)
    return render(request, "console/uls_address.html", _address_context(raw_key))


def spellings(raw_key):
    """{raw_key: address as filed} for every filed spelling of this address: those that
    normalize to the same address (one fix covers them all)."""
    return spellings_many([raw_key])


def spellings_many(raw_keys):
    """spellings() for many addresses at once: two queries however many are ticked (a full
    page of 500, one by one, outlasted the web server's 30 s timeout)."""
    raw_keys = set(raw_keys)
    if not raw_keys:
        return {}
    norms = set(
        License.objects.filter(raw_key__in=raw_keys, norm_key__isnull=False).values_list(
            "norm_key", flat=True
        )
    )
    query = License.objects.filter(Q(raw_key__in=raw_keys) | Q(norm_key__in=norms))
    out = {}
    for lic in query.only("raw_key", "street", "po_box", "city", "state", "zip_code"):
        out.setdefault(lic.raw_key, lic.address_text)
    gone = raw_keys - set(out)  # nobody's filed there any more: just the fix itself
    if gone:
        fixes = dict(
            AddressOverride.objects.filter(raw_key__in=gone).values_list("raw_key", "address")
        )
        out.update({k: fixes.get(k, "") for k in gone})
    return out


def _ticked(post, limit=500):
    """The ticked addresses' raw keys (bad values dropped)."""
    out = []
    for text in post.getlist("keys")[:limit]:
        try:
            out.append(uuid.UUID(text))
        except ValueError:
            continue
    return out


def _fix(request, raw_key):
    _address_context(raw_key)  # 404 for an unknown address
    keys = spellings(raw_key)
    action = request.POST.get("action", "")
    note = request.POST.get("note", "")[:200]
    back = redirect(reverse("console:uls-address", args=[raw_key]))

    def save_all(**fields):
        for key, filed in keys.items():
            AddressOverride.objects.update_or_create(
                raw_key=key,
                defaults={
                    "address": filed[:250],
                    "note": note,
                    "created_by": request.user,
                    **fields,
                },
            )

    if action == "remove":
        AddressOverride.objects.filter(raw_key__in=keys).delete()
        messages.success(request, "Fix removed: the address as filed is used again.")
    elif action == "correct":
        text = request.POST.get("corrected", "").strip()[:250]
        if not text:
            messages.error(request, "Type the corrected address.")
            return back
        found = geocode.lookup_one(text)
        if not found:
            messages.error(
                request,
                "The geocoders couldn't find that address either. Try another spelling, "
                "or pin it on the map.",
            )
            return back
        save_all(action="correct", corrected=text, location=None)
        messages.success(request, f"Corrected address saved; found by {found[2]}.")
    elif action == "pin":
        point = _pin_point(request.POST)
        if point is None:
            messages.error(request, "Click the map or paste coordinates to place the pin first.")
            return back
        lat, lon = point
        save_all(action="pin", corrected="", location=Point(lon, lat, srid=4326))
        messages.success(request, "Pinned.")
    elif action == "ignore":
        save_all(action="ignore", corrected="", location=None)
        problems.forget_count()
        messages.success(request, "Ignored: off the problems list, left as it is.")
        return redirect(reverse("console:uls-problems"))
    elif action in ("zip", "hide"):
        save_all(action=action, corrected="", location=None)
        messages.success(
            request,
            "ZIP code centre accepted." if action == "zip" else "Left off the map.",
        )
    else:
        raise Http404
    if len(keys) > 1:
        messages.info(request, f"Applied to all {len(keys)} spellings of this address.")
    geocode.relocate(*keys)
    problems.forget_count()
    if request.POST.get("next") == "problems":
        return redirect(reverse("console:uls-problems"))
    return back


@staff_member_required
@require_POST
def problems_bulk(request):
    """Ignore (or stop ignoring) the ticked addresses (owner request 2026-12-17). Ignoring
    only takes them off the problems list; their location and geocoding don't change."""
    do = request.POST.get("do", "")
    if do not in ("ignore", "unignore", "pin", "lookup"):
        raise Http404
    if do == "pin":
        return _pin_page(request, request.POST.getlist("keys")[:500])
    if do == "lookup":
        return _lookup(request)
    filed = spellings_many(_ticked(request.POST))
    filed.pop(None, None)
    keys = set(filed)
    done = 0
    if do == "ignore":
        real = set(
            AddressOverride.objects.filter(raw_key__in=keys)
            .exclude(action=AddressOverride.Action.IGNORE)
            .values_list("raw_key", flat=True)
        )
        for key in keys:
            if key in real:
                continue  # a real fix stays
            AddressOverride.objects.update_or_create(
                raw_key=key,
                defaults={"address": filed[key][:250], "action": "ignore", "corrected": "",
                          "location": None, "created_by": request.user},
            )  # fmt: skip
            done += 1
    else:
        done, _ = AddressOverride.objects.filter(
            raw_key__in=keys, action=AddressOverride.Action.IGNORE
        ).delete()
    problems.forget_count()
    if not keys:
        messages.error(request, "Tick the addresses first.")
    elif do == "ignore":
        messages.success(request, f"Ignored {done} address spelling{'s' if done != 1 else ''}.")
    else:
        messages.success(
            request, f"{done} address spelling{'s' if done != 1 else ''} back on the list."
        )
    back = request.POST.get("next", "")
    if not back.startswith("/config/uls/problems/"):
        back = reverse("console:uls-problems")
    return redirect(back)


def _lookup(request):
    """Send the ticked addresses to the chosen geocoder, in the background (owner request
    2026-12-22): what it finds is cached and the licenses move at once."""
    from .tasks import manual_lookup

    back = request.POST.get("next", "")
    if not back.startswith("/config/uls/problems/"):
        back = reverse("console:uls-problems")
    provider = request.POST.get("geocoder", "")
    if provider not in dict(manual.providers()):
        messages.error(request, "Choose a geocoder.")
        return redirect(back)
    keys = set(spellings_many(_ticked(request.POST, manual.MAX_ADDRESSES)))
    keys.discard(None)
    if not keys:
        messages.error(request, "Tick the addresses first.")
        return redirect(back)
    if jobs.running(jobs.LOOKUP_LOCK):
        messages.error(request, "A lookup is already running; try again when it's finished.")
        return redirect(back)
    manual_lookup.delay([str(k) for k in keys], provider, request.user.pk)
    messages.success(
        request,
        f"Looking up the ticked addresses with {manual.LABELS[provider]}. What's found moves "
        "on the map and leaves this list; the result is under Jobs on the FCC ULS Data page.",
    )
    return redirect(back)


def _pin_page(request, texts):
    """Pin several addresses to one place (owner request 2026-12-17: e.g. the PO boxes at one
    post office): the chosen addresses, a map to click, and an address lookup."""
    from apps.core import basemaps

    chosen = {}
    raws = []
    for text in texts:
        try:
            raws.append(uuid.UUID(text))
        except ValueError:
            continue
    for lic in License.objects.filter(raw_key__in=raws).order_by("usi"):
        chosen.setdefault(lic.raw_key, lic)
    if not chosen:
        messages.error(request, "Tick the addresses to pin first.")
        back = request.POST.get("next", "")
        if not back.startswith("/config/uls/problems/"):
            back = reverse("console:uls-problems")
        return redirect(back)
    zips = {zip5(x.zip_code) for x in chosen.values()}
    centre = ZipCentroid.objects.filter(zip_code__in=zips).first()
    return render(
        request,
        "console/uls_pin.html",
        {
            "chosen": [
                {
                    "raw_key": k,
                    "address": x.address_text,
                    "callsign": x.callsign,
                    "maps": x.maps_link,
                }
                for k, x in sorted(chosen.items(), key=lambda kv: kv[1].address_text)
            ],
            "next": request.POST.get("next", ""),
            "map": {
                "point": [centre.location.y, centre.location.x] if centre else None,
                "precision": "zip",
                "pointLabel": "A ZIP code centre of these addresses",
                "lookupUrl": reverse("console:uls-lookup"),
                "lookupPins": True,
                "tileUrl": settings.MAP_TILE_URL,
                "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
                "tileUrlDark": settings.MAP_TILE_URL_DARK,
                "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK
                or settings.MAP_TILE_ATTRIBUTION,
                "basemaps": basemaps.for_map(),
            },
        },
    )


@staff_member_required
@require_POST
def problems_pin(request):
    """Save one pin for every chosen address (and every spelling of each)."""
    point = _pin_point(request.POST)
    if point is None:
        messages.error(
            request, "Click the map, look up an address or paste coordinates to place the pin."
        )
        return _pin_page(request, request.POST.getlist("keys")[:500])
    lat, lon = point
    note = request.POST.get("note", "")[:200]
    keys = spellings_many(_ticked(request.POST))
    keys.pop(None, None)
    point = Point(lon, lat, srid=4326)
    for key, filed in keys.items():
        AddressOverride.objects.update_or_create(
            raw_key=key,
            defaults={"address": filed[:250], "action": "pin", "corrected": "",
                      "location": point, "note": note, "created_by": request.user},
        )  # fmt: skip
    if keys:
        # In the background: moving hundreds of licenses can outlast the web server's 30 s.
        from .tasks import apply_fixes

        apply_fixes.delay([str(k) for k in keys])
    problems.forget_count()
    n = len(keys)
    messages.success(
        request,
        f"Pinned {n} address spelling{'s' if n != 1 else ''} to one place; the licenses move "
        "on the map within a minute.",
    )
    back = request.POST.get("next", "")
    if not back.startswith("/config/uls/problems/"):
        back = reverse("console:uls-problems")
    return redirect(back)


@staff_member_required
def fixes_export(request):
    """Every address fix, to import on another site (owner request 2026-12-17): JSON, or CSV
    for a spreadsheet (?format=csv)."""
    stamp = timezone.localtime().strftime("%Y-%m-%d")
    if request.GET.get("format") == "csv":
        response = HttpResponse(transfer.export_csv(), content_type="text/csv; charset=utf-8")
        name = f"uls-address-fixes-{stamp}.csv"
    else:
        response = HttpResponse(transfer.export_json(), content_type="application/json")
        name = f"uls-address-fixes-{stamp}.json"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


@staff_member_required
@require_POST
def fixes_import(request):
    from . import tasks

    upload = request.FILES.get("file")
    if upload is None:
        messages.error(request, "Choose a fixes file (JSON or CSV) to import.")
        return redirect(reverse("console:uls-problems") + "#fixes")
    report = transfer.import_file(
        upload.read(transfer.MAX_BYTES + 1), request.POST.get("policy", "newer"), request.user
    )
    if report["keys"]:
        tasks.apply_fixes.delay([str(k) for k in report["keys"]])
    problems.forget_count()
    summary = (
        f"Imported: {report['added']} added, {report['updated']} updated, "
        f"{report['unchanged']} unchanged, {report['skipped']} kept as they were here."
    )
    if report["keys"]:
        summary += " The licenses at those addresses are being placed again in the background."
    (messages.success if not report["errors"] else messages.warning)(request, summary)
    if report["errors"]:
        shown = "; ".join((f"row {n}: {why}" if n else why) for n, why in report["errors"][:10])
        more = len(report["errors"]) - 10
        messages.error(
            request,
            f"{len(report['errors'])} row{'s' if len(report['errors']) != 1 else ''} not "
            f"imported: {shown}{f'; and {more} more' if more > 0 else ''}.",
        )
    return redirect(reverse("console:uls-problems") + "#fixes")


@staff_member_required
@require_POST
def lookup(request):
    """Try a corrected address before saving it: {found, lat, lon, provider}."""
    text = request.POST.get("text", "").strip()[:250]
    found = geocode.lookup_one(text) if text else None
    if not found:
        return JsonResponse({"found": False})
    return JsonResponse({"found": True, "lat": found[0], "lon": found[1], "provider": found[2]})


@staff_member_required
def callsign(request):
    """Find a license by callsign and go to its address."""
    call = request.GET.get("call", "").strip().upper()[:10]
    lic = License.objects.filter(Q(callsign=call)).first() if call else None
    if lic is None:
        messages.error(request, f"No active license for {call or 'that callsign'}.")
        return redirect(reverse("console:uls-problems"))
    return redirect(reverse("console:uls-address", args=[lic.raw_key]))
