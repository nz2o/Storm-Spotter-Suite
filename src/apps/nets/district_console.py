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
@require_http_methods(["GET", "POST"])
def page(request):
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
                )  # fmt: skip
                messages.success(request, "Coordinator added.")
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
        "coordinators": district.coordinators.select_related("user"), "count": len(mine),
    })  # fmt: skip
