"""Config → Districts (FR-76 to FR-78): each organization's coordination districts, their
counties and coordinators."""

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from . import districts
from .districts import DistrictProblem
from .models import District, DistrictCoordinator, DistrictCounty, Organization


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@staff_member_required
@require_http_methods(["POST"])
def organizations(request):
    """Add, change, hide or remove a sponsoring organization (clubs, ARES groups, county EMA
    nets…), used by nets, repeaters, schedules and districts."""
    from django.db.models.deletion import ProtectedError

    action = request.POST.get("action", "save")
    org = Organization.objects.filter(pk=_int(request.POST.get("org"))).first()
    name = " ".join(request.POST.get("name", "").split())[:150]
    short = " ".join(request.POST.get("short_name", "").split())[:30]
    if action == "delete" and org is not None:
        try:
            label = org.name
            org.delete()
            messages.success(request, f"Removed {label} (and its districts).")
        except ProtectedError:
            messages.error(
                request, f"{org.name} is used by nets, schedules or repeaters: hide it instead."
            )
        return redirect(reverse("console:districts") + "#organizations")
    if not name:
        messages.error(request, "Give the organization a name.")
        return redirect(reverse("console:districts") + "#organizations")
    clash = Organization.objects.filter(name__iexact=name)
    if org is not None:
        clash = clash.exclude(pk=org.pk)
    if clash.exists():
        messages.error(request, f"There's already an organization called “{name}”.")
        return redirect(reverse("console:districts") + "#organizations")
    if org is None:
        org = Organization(created_by=request.user)
    org.name, org.short_name = name, short
    org.notes = request.POST.get("notes", "").strip()[:2000]
    org.is_active = action == "add" or bool(request.POST.get("is_active"))
    org.modified_by = request.user
    org.save()
    messages.success(request, f"Saved {org.name}.")
    return redirect(reverse("console:districts") + f"?org={org.pk}#organizations")


@staff_member_required
@require_http_methods(["POST"])
def org_roles(request, org_id):
    """An organization's own roles (custom titles), added, marked vacant/filled or removed."""
    from .models import OrganizationRole

    org = get_object_or_404(Organization, pk=org_id)
    action = request.POST.get("action")
    try:
        if action == "add":
            districts.add_org_role(
                org, request.POST.get("title", ""), who=request.POST.get("who", ""),
                name=request.POST.get("name", ""), callsign=request.POST.get("callsign", ""),
                phone=request.POST.get("phone", ""), email=request.POST.get("email", ""),
                vacant=bool(request.POST.get("vacant")),
            )  # fmt: skip
            messages.success(request, "Role added.")
        else:
            role = OrganizationRole.objects.filter(
                organization=org, pk=_int(request.POST.get("role"))
            ).first()
            if role is None:
                raise Http404
            if action == "vacant":
                districts.set_vacant(role, request.POST.get("on") == "1")
                messages.success(request, "Marked vacant." if role.vacant else "Marked filled.")
            elif action == "remove":
                role.delete()
                messages.success(request, "Role removed.")
            else:
                raise Http404
    except DistrictProblem as exc:
        messages.error(request, str(exc))
    return redirect(reverse("console:districts") + f"?org={org.pk}#roles")


@staff_member_required
@require_http_methods(["GET", "POST"])
def page(request):
    from django.db.models import Count as _Count

    all_orgs = Organization.objects.annotate(
        n_districts=_Count("districts", distinct=True), n_nets=_Count("nets", distinct=True)
    ).order_by("-is_active", "name")
    orgs = Organization.objects.filter(is_active=True).order_by("name")
    org = (
        orgs.filter(pk=_int(request.GET.get("org") or request.POST.get("org"))).first()
        or orgs.first()
    )
    if request.method == "POST" and org is not None:
        try:
            d = districts.save_district(
                org, request.user, request.POST.get("name"), request.POST.get("code"),
                color=request.POST.get("color"),
            )  # fmt: skip
            messages.success(request, f"District “{d.name}” made: now choose its counties.")
            return redirect("console:district", d.pk)
        except DistrictProblem as exc:
            messages.error(request, str(exc))
    rows = []
    if org is not None:
        from django.db.models import Count

        rows = org.districts.annotate(n=Count("counties", distinct=True),
                                      c=Count("coordinators", distinct=True))  # fmt: skip
    total = districts.site_counties().count()
    covered = DistrictCounty.objects.filter(organization=org).count() if org else 0
    return render(request, "console/districts.html", {
        "roles": org.roles.select_related("user") if org else [],
        "all_orgs": all_orgs,
        "orgs": orgs, "org": org, "rows": rows, "colors": districts.COLORS,
        "total": total, "covered": covered,
    })  # fmt: skip


@staff_member_required
@require_http_methods(["GET", "POST"])
def edit(request, pk):
    district = get_object_or_404(District.objects.select_related("organization"), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action", "save")
        try:
            if action == "save":
                districts.save_district(
                    district.organization, request.user, request.POST.get("name"),
                    request.POST.get("code"), request.POST.get("notes"), request.POST.get("color"),
                    bool(request.POST.get("is_active")), _int(request.POST.get("sort")), district,
                )  # fmt: skip
                messages.success(request, "Saved.")
            elif action == "counties":
                n = districts.set_counties(district, request.POST.getlist("county"), request.user)
                messages.success(
                    request,
                    f"{n} count{'y' if n == 1 else 'ies'} saved; the outline updates in a moment.",
                )
            elif action == "coordinator":
                districts.add_coordinator(
                    district, who=request.POST.get("who", ""), title=request.POST.get("title", ""),
                    name=request.POST.get("name", ""), callsign=request.POST.get("callsign", ""),
                    phone=request.POST.get("phone", ""), email=request.POST.get("email", ""),
                    county=request.POST.get("county_for", ""),
                    vacant=bool(request.POST.get("vacant")),
                )  # fmt: skip
                messages.success(request, "Coordinator added.")
            elif action == "vacant":
                c = DistrictCoordinator.objects.filter(
                    district=district, pk=_int(request.POST.get("coordinator"))
                ).first()
                if c is not None:
                    districts.set_vacant(c, request.POST.get("on") == "1")
                    messages.success(request, "Marked vacant." if c.vacant else "Marked filled.")
            elif action == "remove_coordinator":
                DistrictCoordinator.objects.filter(
                    district=district, pk=_int(request.POST.get("coordinator"))
                ).delete()
                messages.success(request, "Coordinator removed.")
            elif action == "outline":
                from .tasks import district_shape

                district_shape.delay(district.pk)
                messages.success(request, "Redrawing the outline.")
            elif action == "delete":
                org = district.organization_id
                district.delete()
                messages.success(request, "District removed.")
                return redirect(reverse("console:districts") + f"?org={org}")
            else:
                raise Http404
        except DistrictProblem as exc:
            messages.error(request, str(exc))
        return redirect("console:district", district.pk)
    mine = set(district.counties.values_list("county_id", flat=True))
    others = {
        c.county_id: c.district.name
        for c in DistrictCounty.objects.filter(organization=district.organization_id)
        .exclude(district=district).select_related("district")
    }  # fmt: skip
    groups = {}
    for z in districts.site_counties():
        groups.setdefault(f"{z.state} · {z.cwa}", []).append({
            "ugc": z.ugc, "label": districts.county_label(z), "mine": z.ugc in mine,
            "other": others.get(z.ugc, ""),
        })  # fmt: skip
    return render(request, "console/district.html", {
        "d": district, "groups": sorted(groups.items()), "colors": districts.COLORS,
        "coordinators": districts.coordinators_in_order(district),
        "my_counties": sorted(
            (c.county_id, districts.county_label(c.county))
            for c in district.counties.select_related("county")
        ),
        "count": len(mine),
    })  # fmt: skip
