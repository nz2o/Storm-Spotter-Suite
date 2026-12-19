"""Config → Map → Place lists (admin service; FR-181, FR-182): requests to make a person's list
public (approve or decline), the public lists (the site owns them once approved), the icon
library and the place-list settings. The list editor for public lists is the public site's,
served here too."""

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import config, list_views, lists
from .lists import ListProblem
from .models import PlaceIcon, PlaceList


def _back(anchor=""):
    return redirect(reverse("console:place-lists") + (f"#{anchor}" if anchor else ""))


@staff_member_required
@require_GET
def page(request):
    waiting = (
        PlaceList.objects.filter(status=PlaceList.Status.REQUESTED)
        .select_related("owner")
        .annotate(n=Count("items"))
        .order_by("requested_at")
    )
    public = (
        PlaceList.objects.filter(status=PlaceList.Status.PUBLIC)
        .select_related("submitted_by", "reviewed_by")
        .annotate(n=Count("items"))
    )
    icons = (
        PlaceIcon.objects.filter(is_public=True)
        .defer("data")
        .select_related("owner")
        .annotate(uses=Count("items"))
    )
    private_icons = (
        PlaceIcon.objects.filter(is_public=False)
        .defer("data")
        .select_related("owner")
        .annotate(uses=Count("items"))
        .order_by("owner__username", "name")
    )
    people = PlaceList.objects.filter(owner__isnull=False).aggregate(
        people=Count("owner", distinct=True), lists=Count("id")
    )
    return render(
        request,
        "console/place_lists.html",
        {
            "waiting": waiting,
            "public": public,
            "icons": icons,
            "private_icons": private_icons,
            "people": people,
            "settings": config.get(),
            "colors": lists.COLOR_CHOICES,
            "list_max_choices": config.LIST_MAX_CHOICES,
            "list_items_choices": config.LIST_ITEMS_CHOICES,
            "area_points_choices": config.AREA_POINTS_CHOICES,
            "icon_max_choices": config.ICON_MAX_CHOICES,
        },
    )


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@staff_member_required
@require_POST
def act(request, pk):
    lst = PlaceList.objects.filter(pk=pk).first()
    if lst is None:
        raise Http404
    action = request.POST.get("action")
    try:
        if action == "approve":
            lists.approve(
                lst,
                request.user,
                default_on=bool(request.POST.get("default_on")),
                sort=_int(request.POST.get("sort")),
                in_alerts=bool(request.POST.get("in_alerts")),
            )
            messages.success(request, f"“{lst.name}” is public.")
        elif action == "decline":
            lists.decline(lst, request.user, request.POST.get("note", ""))
            messages.success(request, f"Declined “{lst.name}”: it's private again.")
        elif action == "save" and lst.is_public:
            lists.update_list(
                lst, request.user, request.POST.get("name"), request.POST.get("color")
            )
            lst.is_enabled = bool(request.POST.get("is_enabled"))
            lst.default_on = bool(request.POST.get("default_on"))
            lst.in_alerts = bool(request.POST.get("in_alerts"))
            lst.sort = _int(request.POST.get("sort"), lst.sort)
            lst.save(update_fields=["is_enabled", "default_on", "in_alerts", "sort", "modified_at"])
            messages.success(request, "Saved.")
        elif action == "return" and lst.is_public:
            lists.return_to_submitter(lst, request.user)
            messages.success(request, f"“{lst.name}” went back to its submitter as a private list.")
        elif action == "delete" and lst.is_public:
            lst.delete()
            messages.success(request, "Public list removed.")
        else:
            raise Http404
    except ListProblem as exc:
        messages.error(request, str(exc))
    return _back("public" if action in ("save", "return", "delete") else "waiting")


@staff_member_required
@require_http_methods(["GET", "POST"])
def view(request, pk):
    """A list on the admin service: a request to review (read only) or a public list (the
    editor)."""
    lst = PlaceList.objects.filter(pk=pk).exclude(status=PlaceList.Status.PRIVATE).first()
    if lst is None:
        raise Http404
    return render(
        request,
        "placefiles/list_edit.html",
        {
            "lst": lst,
            "status_label": dict(PlaceList.Status.choices)[lst.status],
            "editor": {
                **list_views.editor_config(request, lst, admin=True),
                "readOnly": not lst.is_public,
            },
            "colors": lists.COLOR_CHOICES,
            "admin": True,
        },
    )


@staff_member_required
@require_http_methods(["POST"])
def items(request, pk):
    return list_views.items_api(request, pk, admin=True)


@staff_member_required
@require_http_methods(["POST", "DELETE"])
def item(request, pk, item_id):
    return list_views.items_api(request, pk, item_id, admin=True)


@staff_member_required
@require_http_methods(["GET", "POST"])
def icons(request):
    """The editor's icon list and uploads (an administrator's upload used in a public list
    becomes public)."""
    return list_views.icons_api(request)


@staff_member_required
@require_POST
def icon_add(request):
    upload = request.FILES.get("icon")
    if upload is None:
        messages.error(request, "Choose an image.")
        return _back("icons")
    try:
        lists.add_icon(request.user, upload, request.POST.get("name", ""), site=True)
        messages.success(request, "Icon added to the site library.")
    except ListProblem as exc:
        messages.error(request, str(exc))
    return _back("icons")


@staff_member_required
@require_POST
def icon_delete(request, pk):
    icon = PlaceIcon.objects.filter(pk=pk).first()
    if icon is None:
        raise Http404
    try:
        lists.delete_icon(icon)
        messages.success(request, "Icon removed.")
    except ListProblem as exc:
        messages.error(request, str(exc))
    return _back("icons")


@staff_member_required
@require_POST
def settings_save(request):
    config.save(
        by=request.user,
        list_max=_int(request.POST.get("list_max"), -1),
        list_items_max=_int(request.POST.get("list_items_max"), -1),
        area_points_max=_int(request.POST.get("area_points_max"), -1),
        icon_max=_int(request.POST.get("icon_max"), -1),
        list_review_channel=request.POST.get("list_review_channel", ""),
    )
    messages.success(request, "Place list settings saved.")
    return _back("settings")
