"""Coordination districts (FR-76 to FR-78; owner request 2026-12-16).

Each sponsoring organization (nets_organization) carves the counties of the site's CWAs into
its own districts; two organizations can carve the same counties differently, and within one
organization a county is in at most one district. A district has coordinators: a linked
account or a standalone contact (name, callsign, phone, email).

Shown as the map's *Districts* layer (one per organization, in Layers), a page listing them
with their coordinators (signed in and approved: contact details are for them only), and a
GR placefile topic (FR-79). The district's outline is the union of its counties' shapes,
fetched from NWS when a county doesn't have one yet.
"""

import json
import logging

from django.db import transaction
from django.db.models import Count, Q

from .models import District, DistrictCoordinator, DistrictCounty, Organization

logger = logging.getLogger(__name__)

COLORS = [
    ("#7cc4fa", "Blue"), ("#34d399", "Green"), ("#fbbf24", "Amber"), ("#f87171", "Red"),
    ("#c084fc", "Purple"), ("#f472b6", "Pink"), ("#fb923c", "Orange"), ("#e5e7eb", "White"),
]  # fmt: skip


class DistrictProblem(ValueError):
    """Shown to the administrator."""


def site_counties():
    """The counties of the site's selected CWAs (alerts_zone, type county)."""
    from apps.alerts.models import Office, Zone

    codes = list(Office.objects.filter(is_selected=True).values_list("code", flat=True))
    return Zone.objects.filter(zone_type="county", cwa__in=codes).order_by("state", "name", "ugc")


def county_label(zone):
    return f"{zone.name or zone.ugc}, {zone.state}" if zone.name else zone.ugc


def organizations_with_districts():
    return (
        Organization.objects.filter(is_active=True)
        .annotate(n=Count("districts", filter=Q(districts__is_active=True)))
        .filter(n__gt=0)
        .order_by("name")
    )


def clean_color(value):
    value = (value or "").strip().lower()
    return value if value in dict(COLORS) else COLORS[0][0]


def save_district(org, by, name, code="", notes="", color="", is_active=True, sort=0,
                  district=None):  # fmt: skip
    name = " ".join((name or "").split())[:80]
    if not name:
        raise DistrictProblem("Give the district a name.")
    clash = District.objects.filter(organization=org, name__iexact=name)
    if district is not None:
        clash = clash.exclude(pk=district.pk)
    if clash.exists():
        raise DistrictProblem(f"{org} already has a district called “{name}”.")
    if district is None:
        district = District(organization=org, created_by=by)
    district.name = name
    district.code = " ".join((code or "").split())[:20]
    district.notes = (notes or "").strip()[:2000]
    district.color = clean_color(color)
    district.is_active = bool(is_active)
    district.sort = sort
    district.modified_by = by
    district.save()
    return district


def set_counties(district, ugcs, by=None):
    """Make these the district's counties. A county another district of the same
    organization has is refused (named), so nothing changes."""
    from apps.alerts.models import Zone

    wanted = set(Zone.objects.filter(zone_type="county", ugc__in=list(ugcs or [])).values_list(
        "ugc", flat=True))  # fmt: skip
    taken = (
        DistrictCounty.objects.filter(organization=district.organization_id, county_id__in=wanted)
        .exclude(district=district)
        .select_related("district", "county")
    )
    if taken:
        names = ", ".join(f"{county_label(t.county)} ({t.district.name})" for t in taken[:6])
        raise DistrictProblem(f"Already in another district of {district.organization}: {names}.")
    with transaction.atomic():
        DistrictCounty.objects.filter(district=district).exclude(county_id__in=wanted).delete()
        have = set(
            DistrictCounty.objects.filter(district=district).values_list("county_id", flat=True)
        )
        DistrictCounty.objects.bulk_create([
            DistrictCounty(district=district, organization_id=district.organization_id, county_id=u)
            for u in sorted(wanted - have)
        ])  # fmt: skip
        district.modified_by = by
        district.save(update_fields=["modified_by", "modified_at"])
    from .tasks import district_shape

    transaction.on_commit(lambda: district_shape.delay(district.pk))
    return len(wanted)


def refresh_shape(district_id, client=None):
    """Fetch any missing county shapes, then store the district's outline (their union)."""
    from apps.alerts.models import Zone
    from apps.alerts.offices import ensure_zone_geometries, zones_union

    district = District.objects.filter(pk=district_id).first()
    if district is None:
        return None
    ugcs = list(district.counties.values_list("county_id", flat=True))
    if Zone.objects.filter(ugc__in=ugcs, geom__isnull=True).exists():
        if client is None:
            from apps.alerts.nws import NWSClient

            client = NWSClient()
        ensure_zone_geometries(ugcs, client)
    district.geom = zones_union(ugcs)
    district.save(update_fields=["geom"])
    return district.geom


def _person(who):
    from apps.accounts.models import User

    who = (who or "").strip()
    found = (
        User.objects.filter(approval_status=User.Approval.APPROVED, is_active=True)
        .filter(Q(callsign__iexact=who) | Q(username__iexact=who) | Q(email__iexact=who))
        .distinct()
        if who
        else User.objects.none()
    )
    if len(found) != 1:
        raise DistrictProblem(
            f"No approved account matches “{who}”." if not found
            else f"More than one account matches “{who}”."
        )  # fmt: skip
    return found[0]


def add_coordinator(district, who="", title="", name="", callsign="", phone="", email=""):
    """A linked account (who: callsign, username or email), or a standalone contact."""
    title = " ".join((title or "").split())[:60] or "Coordinator"
    top = district.coordinators.order_by("-sort").values_list("sort", flat=True).first() or 0
    if who:
        user = _person(who)
        if district.coordinators.filter(user=user).exists():
            raise DistrictProblem(f"{user.display_name} is already a coordinator here.")
        return DistrictCoordinator.objects.create(district=district, user=user, title=title,
                                                  sort=top + 1)  # fmt: skip
    name = " ".join((name or "").split())[:100]
    if not name:
        raise DistrictProblem("Give an account (callsign, username or email) or a name.")
    email = (email or "").strip()[:254]
    if email and "@" not in email:
        raise DistrictProblem("That email address doesn't look right.")
    return DistrictCoordinator.objects.create(
        district=district, title=title, name=name, callsign=(callsign or "").strip().upper()[:10],
        phone=(phone or "").strip()[:30], email=email, sort=top + 1,
    )  # fmt: skip


# --- what people see ------------------------------------------------------------------------


def _coordinators(district, contacts):
    out = []
    for c in district.coordinators.select_related("user"):
        row = {"title": c.title, "name": c.display_name}
        if contacts:
            row.update(phone=c.contact_phone, email=c.contact_email)
        out.append(row)
    return out


def features(org, contacts=False):
    """An organization's active districts as GeoJSON (outlines simplified for the map)."""
    from apps.core.mapdata import _geometry

    out = []
    rows = org.districts.filter(is_active=True, geom__isnull=False).annotate(n=Count("counties"))
    for d in rows:
        out.append({
            "type": "Feature",
            "geometry": _geometry(d.geom, 0.003),
            "properties": {
                "id": d.pk, "name": d.name, "code": d.code, "color": d.color,
                "organization": str(org), "counties": d.n,
                "coordinators": _coordinators(d, contacts),
            },
        })  # fmt: skip
    return {"type": "FeatureCollection", "features": out}


def catalog():
    """The map's Districts layers: one per organization that has districts."""
    from django.urls import reverse

    return [
        {"id": o.pk, "name": str(o), "url": reverse("map-districts", args=[o.pk])}
        for o in organizations_with_districts()
    ]


def listing(contacts=False):
    """[(organization, [(district, [county labels], coordinators)])] for the Districts page."""
    out = []
    for org in organizations_with_districts():
        rows = []
        for d in org.districts.filter(is_active=True).prefetch_related("counties__county"):
            counties = sorted(county_label(c.county) for c in d.counties.all())
            rows.append((d, counties, _coordinators(d, contacts)))
        out.append((org, rows))
    return out


def geojson_text(data):
    return json.dumps(data, separators=(",", ":"))
