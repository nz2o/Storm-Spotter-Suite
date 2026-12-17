"""Config → Polling → Placefiles (admin service): site-wide placefiles, from a live URL or
an uploaded file, and the placefile settings. Shown as a collapsible section of the Polling
page; these views save and come back to it. Also Config → GR Placefile Streams (the site's
own data as GR placefiles, FR-79), a page of its own."""

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.reports.feed import REPORT_HOURS

from . import config, service
from .models import FeedKey, Placefile
from .views import read_upload

PUBLIC = "spotter.urls_public"


def _back(anchor="placefiles"):
    return redirect(reverse("console:polling") + "?placefiles=open#" + anchor)


@staff_member_required
def placefiles_page(request):
    """The old Config → Placefiles address: the section now lives on Polling."""
    return _back()


def section_context():
    """What the Polling page's Placefiles section shows."""
    from . import demand

    rows = []
    for p in Placefile.objects.filter(owner__isnull=True).prefetch_related("assets"):
        missing = service.missing_assets(p)
        in_use = p.kind == Placefile.Kind.URL and (p.on_slack or demand.wanted(p.pk))
        rows.append({"p": p, "missing": missing, "in_use": in_use})
    users = (
        Placefile.objects.filter(owner__isnull=False)
        .values("owner")
        .aggregate(people=Count("owner", distinct=True), files=Count("id"))
    )
    return {
        "rows": rows,
        "settings": config.get(),
        "user_max_choices": config.USER_MAX_CHOICES,
        "max_mb_choices": config.MAX_MB_CHOICES,
        "user_counts": users,
        "failing": Placefile.objects.filter(
            Q(kind="url") & ~Q(fetch_error="") & Q(owner__isnull=True)
        ).count(),
    }


def _flags(request, placefile):
    placefile.is_enabled = bool(request.POST.get("is_enabled"))
    placefile.default_on = bool(request.POST.get("default_on"))
    placefile.on_slack = bool(request.POST.get("on_slack"))
    if placefile.kind == Placefile.Kind.URL:
        placefile.send_location = bool(request.POST.get("send_location"))
    refresh = request.POST.get("refresh", "").strip()
    if refresh:
        try:
            placefile.refresh_seconds = max(service.MIN_REFRESH, int(refresh))
            placefile.refresh_override = True
        except ValueError:
            pass
    elif placefile.refresh_override:
        placefile.refresh_override = False
        placefile.refresh_seconds = max(
            service.MIN_REFRESH,
            (placefile.parsed or {}).get("refresh") or service.DEFAULT_REFRESH,
        )
    try:
        placefile.sort = int(request.POST.get("sort", placefile.sort))
    except ValueError:
        pass


@staff_member_required
@require_POST
def placefile_add(request):
    kind = request.POST.get("kind")
    name = request.POST.get("name", "").strip()[:200]
    if kind == "url":
        url = request.POST.get("url", "").strip()
        try:
            URLValidator(schemes=["http", "https"])(url)
        except ValidationError:
            messages.error(request, "Enter an http:// or https:// URL.")
            return _back("placefile-add")
        placefile = Placefile(
            owner=None, kind=Placefile.Kind.URL, url=url, name=name,
            created_by=request.user, modified_by=request.user,
        )  # fmt: skip
        _flags(request, placefile)
        placefile.save()
        fetched = service.fetch(placefile)  # names it from its Title when no name was given
        if not placefile.name:
            placefile.name = url.split("?")[0].rsplit("/", 1)[-1][:200] or "Placefile"
            placefile.save(update_fields=["name"])
        if fetched:
            messages.success(
                request,
                f"Added “{placefile.name}”: {placefile.item_count} item(s); "
                f"refreshes every {placefile.refresh_seconds} s.",
            )
        else:
            messages.warning(
                request, f"Added “{placefile.name}”, but the first fetch failed: "
                f"{placefile.fetch_error}. It will keep trying."
            )  # fmt: skip
        return _back(f"pf-{placefile.pk}")
    try:
        text, files, file_name = read_upload(request)
        placefile, problems = service.create_upload(None, name, text, files, by=request.user)
    except service.PlacefileProblem as exc:
        messages.error(request, str(exc))
        return _back("placefile-add")
    if not name and placefile.name == "Placefile":
        placefile.name = file_name.rsplit(".", 1)[0][:200]
    _flags(request, placefile)
    placefile.save()
    messages.success(request, f"Added “{placefile.name}”: {placefile.item_count} item(s).")
    for problem in problems:
        messages.warning(request, problem)
    return _back(f"pf-{placefile.pk}")


@staff_member_required
@require_POST
def placefile_change(request, pk):
    placefile = Placefile.objects.filter(owner__isnull=True, pk=pk).first()
    if placefile is None:
        raise Http404
    action = request.POST.get("action", "save")
    if action == "delete":
        name = placefile.name
        placefile.delete()
        messages.success(request, f"Removed “{name}”.")
        return _back()
    if action == "fetch" and placefile.kind == Placefile.Kind.URL:
        if service.fetch(placefile):
            messages.success(
                request, f"Fetched “{placefile.name}”: {placefile.item_count} item(s)."
            )
        else:
            messages.error(request, f"Fetch failed: {placefile.fetch_error}")
        return _back(f"pf-{placefile.pk}")
    if action == "replace" and placefile.kind == Placefile.Kind.UPLOAD:
        try:
            text, files, _name = read_upload(request)
            problems = service.replace_text(placefile, text, files, by=request.user)
        except service.PlacefileProblem as exc:
            messages.error(request, str(exc))
            return _back(f"pf-{placefile.pk}")
        messages.success(request, f"Replaced: {placefile.item_count} item(s).")
        for problem in problems:
            messages.warning(request, problem)
        return _back(f"pf-{placefile.pk}")
    if action == "files":
        files = {f.name: f.read() for f in request.FILES.getlist("assets")[:20]}
        for problem in service.attach_files(placefile, files):
            messages.warning(request, problem)
        messages.success(request, "Files added.")
        return _back(f"pf-{placefile.pk}")
    name = request.POST.get("name", "").strip()[:200]
    if name:
        placefile.name = name
    if placefile.kind == Placefile.Kind.URL:
        url = request.POST.get("url", "").strip()
        if url and url != placefile.url:
            try:
                URLValidator(schemes=["http", "https"])(url)
                placefile.url = url
                placefile.attempted_at = None  # fetch at the next check
            except ValidationError:
                messages.error(request, "Enter an http:// or https:// URL.")
                return _back(f"pf-{placefile.pk}")
    _flags(request, placefile)
    placefile.modified_by = request.user
    placefile.save()
    messages.success(request, f"Saved “{placefile.name}”.")
    return _back(f"pf-{placefile.pk}")


@staff_member_required
@require_POST
def placefile_settings(request):
    try:
        user_max = int(request.POST.get("user_max", config.DEFAULTS["user_max"]))
    except ValueError:
        user_max = config.DEFAULTS["user_max"]
    if user_max not in config.USER_MAX_CHOICES:
        user_max = config.DEFAULTS["user_max"]
    try:
        max_mb = int(request.POST.get("max_mb", config.DEFAULTS["max_mb"]))
    except ValueError:
        max_mb = config.DEFAULTS["max_mb"]
    if max_mb not in config.MAX_MB_CHOICES:
        max_mb = config.DEFAULTS["max_mb"]

    config.save(
        by=request.user, allow_private=bool(request.POST.get("allow_private")),
        user_max=user_max, max_mb=max_mb,
    )  # fmt: skip
    messages.success(request, "Placefile settings saved.")
    return _back("placefile-settings")


@staff_member_required
def gr_streams_page(request):
    """Config → GR Placefile Streams: this site's own data as GR placefiles (FR-79), one
    per topic. Which topics are offered, who may use them, the report window, the refresh."""
    from django.shortcuts import render

    if request.method == "POST":

        def _choice(name, allowed, cast=int):
            try:
                value = cast(request.POST.get(name, ""))
            except ValueError:
                return config.DEFAULTS[name]
            return value if value in allowed else config.DEFAULTS[name]

        config.save(
            by=request.user,
            feeds=[c for c, _, _ in config.FEED_TOPICS if request.POST.get(f"feed_{c}")],
            feeds_seen=[c for c, _, _ in config.FEED_TOPICS],
            feed_access=_choice("feed_access", dict(config.FEED_ACCESS_CHOICES), str),
            feed_hours=_choice("feed_hours", REPORT_HOURS),
            feed_refresh=_choice("feed_refresh", config.FEED_REFRESH_CHOICES),
        )
        messages.success(request, "GR placefile stream settings saved.")
        return redirect("console:gr-streams")
    keys = FeedKey.objects.order_by("-last_used_at")
    return render(
        request,
        "console/gr_streams.html",
        {
            "settings": config.get(),
            "topics": config.FEED_TOPICS,
            "access_choices": config.FEED_ACCESS_CHOICES,
            "refresh_choices": config.FEED_REFRESH_CHOICES,
            "hours_choices": REPORT_HOURS,
            "key_count": keys.count(),
            "used_count": keys.filter(last_used_at__isnull=False).count(),
            # The plain links (public site), for when access is "open".
            "plain": [
                (label, settings.PUBLIC_BASE_URL + reverse("gr-feed", args=[code], urlconf=PUBLIC))
                for code, label, private in config.FEED_TOPICS
                if not private
            ],
        },
    )
