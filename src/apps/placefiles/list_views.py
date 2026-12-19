"""Place lists on the public site (FR-90, FR-91, FR-181, FR-182): a person's own lists
(/places/), the list editor, the map's data and the icon images. The editor is also served on
the admin service for public lists (apps.placefiles.list_console), from the same views."""

import hashlib
import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import NoReverseMatch, reverse
from django.views.decorators.http import require_GET, require_http_methods

from apps.core import basemaps

from . import config, hub, lists
from .lists import ListProblem
from .models import PlaceIcon, PlaceItem, PlaceList


def _center():
    from apps.accounts.views import _profile_center

    return list(_profile_center())


def _status_label(lst):
    return dict(PlaceList.Status.choices)[lst.status]


@login_required
@require_http_methods(["GET", "POST"])
def index(request):
    """/places/: my lists (make, rename, delete, ask to make public) and the public ones."""
    if request.method == "POST":
        try:
            lst = lists.create_list(
                request.user, request.POST.get("name"), request.POST.get("color")
            )
        except ListProblem as exc:
            messages.error(request, str(exc))
            return redirect("place-lists")
        return redirect("place-list", lst.pk)
    from django.db.models import Count

    mine = lists.own(request.user).annotate(n=Count("items"))
    public = (
        PlaceList.objects.filter(status=PlaceList.Status.PUBLIC, is_enabled=True)
        .annotate(n=Count("items"))
        .select_related("submitted_by")
    )
    cfg = config.get()
    return render(
        request,
        "placefiles/lists.html",
        {
            "mine": mine,
            "public": public,
            "limit": cfg["list_max"],
            "colors": lists.COLOR_CHOICES,
            **hub.tabs("lists"),
        },
    )


def editor_config(request, lst, admin=False):
    """What the list editor's script needs (also used by the admin service's copy)."""
    ns = "console:" if admin else ""
    try:
        lookup = reverse("account_places_lookup")
    except NoReverseMatch:
        lookup = ""
    return {
        "list": {"id": lst.pk, "name": lst.name, "color": lst.color, "public": lst.is_public},
        "items": [lists.item_json(i) for i in lst.items.select_related(None)],
        "itemsUrl": reverse(ns + "place-list-items", args=[lst.pk]),
        "iconsUrl": reverse(ns + "place-icons"),
        "lookupUrl": lookup,
        "emoji": lists.EMOJI_CHOICES,
        "center": _center(),
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "tileUrlDark": settings.MAP_TILE_URL_DARK,
        "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK or settings.MAP_TILE_ATTRIBUTION,
        "maxPoints": config.get()["area_points_max"],
        "basemaps": basemaps.for_map(),
        "markerIcon": static("vendor/leaflet/images/marker-icon.png"),
    }


def _editable_or_404(request, pk, admin=False):
    lst = lists.editable(request.user, pk)
    if (
        lst is None
        or (admin and not lst.is_public)
        or (not admin and lst.owner_id != request.user.pk)
    ):
        raise Http404
    return lst


@login_required
@require_http_methods(["GET", "POST"])
def edit(request, pk):
    """/places/<id>/: the list editor, and the list's own actions (rename, colour, delete, ask
    to make public, withdraw the request)."""
    lst = _editable_or_404(request, pk)
    if request.method == "POST":
        action = request.POST.get("action", "save")
        try:
            if action == "save":
                lists.update_list(
                    lst, request.user, request.POST.get("name"), request.POST.get("color"),
                    in_alerts=bool(request.POST.get("in_alerts")),
                )  # fmt: skip
                messages.success(request, "List saved.")
            elif action == "delete":
                lst.delete()
                messages.success(request, "List removed.")
                return redirect("place-lists")
            elif action == "request":
                lists.request_public(lst, request.user, request.POST.get("note", ""))
                messages.success(
                    request,
                    "Asked the administrators to make it public. You can keep changing it "
                    "while it waits.",
                )
            elif action == "withdraw":
                lists.withdraw(lst, request.user)
                messages.success(request, "Request withdrawn: the list is private.")
        except ListProblem as exc:
            messages.error(request, str(exc))
        return redirect("place-list", lst.pk)
    return render(
        request,
        "placefiles/list_edit.html",
        {
            "lst": lst,
            "status_label": _status_label(lst),
            "editor": editor_config(request, lst),
            "colors": lists.COLOR_CHOICES,
            "export_url": reverse("place-list-export", args=[lst.pk]),
            "admin": False,
        },
    )


def _json_body(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        return {}


def items_api(request, pk, item_id=None, admin=False):
    """POST: add a place (no item_id) or change one; DELETE: remove one. JSON in and out."""
    lst = _editable_or_404(request, pk, admin=admin)
    item = None
    if item_id is not None:
        item = PlaceItem.objects.filter(list=lst, pk=item_id).first()
        if item is None:
            raise Http404
    if request.method == "DELETE":
        if item is None:
            raise Http404
        lists.delete_item(lst, request.user, item)
        return JsonResponse({"ok": True})
    try:
        item = lists.save_item(lst, request.user, _json_body(request), item)
    except ListProblem as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "item": lists.item_json(item)})


@login_required
@require_http_methods(["POST"])
def items(request, pk):
    return items_api(request, pk)


@login_required
@require_http_methods(["POST", "DELETE"])
def item(request, pk, item_id):
    return items_api(request, pk, item_id)


def icons_api(request, site=False):
    """GET: the icons this person may pick (theirs and the public ones). POST: upload one."""
    if request.method == "POST":
        upload = request.FILES.get("icon")
        if upload is None:
            return JsonResponse({"ok": False, "error": "Choose an image."}, status=400)
        try:
            icon = lists.add_icon(request.user, upload, request.POST.get("name", ""), site=site)
        except ListProblem as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        return JsonResponse({"ok": True, "icon": _icon_row(icon, request.user)})
    rows = lists.icons_for(request.user).defer("data")
    return JsonResponse({"icons": [_icon_row(i, request.user) for i in rows]})


def _icon_row(icon, user):
    return {
        "id": icon.pk,
        "name": icon.name,
        "url": lists.icon_url(icon.pk),
        "mine": icon.owner_id == user.pk,
        "public": icon.is_public,
    }


@login_required
@require_http_methods(["GET", "POST"])
def icons(request):
    return icons_api(request)


@require_GET
def icon_png(request, pk):
    """An icon image: public ones to anyone (cached long), a private one to its owner or an
    administrator."""
    icon = PlaceIcon.objects.filter(pk=pk).first()
    if icon is None or not lists.can_see_icon(request.user, icon):
        raise Http404
    etag = f'"{icon.sha256[:20]}"'
    if request.headers.get("If-None-Match") == etag:
        return HttpResponse(status=304)
    response = HttpResponse(bytes(icon.data), content_type="image/png")
    response["ETag"] = etag
    response["Cache-Control"] = (
        "public, max-age=86400" if icon.is_public else "private, max-age=3600"
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _visible_or_404(request, pk):
    lst = lists.visible(request.user).filter(pk=pk).first()
    if lst is None:
        raise Http404
    return lst


@require_GET
def data(request, pk):
    """A list's places as GeoJSON for the map."""
    lst = _visible_or_404(request, pk)
    stamp = f"{lst.pk}:{lst.modified_at.isoformat()}:{lst.color}"
    etag = '"' + hashlib.sha1(stamp.encode()).hexdigest()[:20] + '"'  # noqa: S324
    if request.headers.get("If-None-Match") == etag:
        return HttpResponse(status=304)
    response = JsonResponse(lists.geojson(lst))
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    return response


@login_required
@require_GET
def export(request, pk):
    """Download a list (your own or a public one) as GeoJSON."""
    lst = _visible_or_404(request, pk)
    response = JsonResponse(
        lists.export(lst), json_dumps_params={"ensure_ascii": False, "indent": 1}
    )
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in lst.name).strip() or "places"
    response["Content-Disposition"] = f'attachment; filename="{safe}.geojson"'
    return response
