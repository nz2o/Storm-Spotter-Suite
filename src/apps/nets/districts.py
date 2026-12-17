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

from .models import District, DistrictCoordinator, DistrictCounty, Organization, OrganizationRole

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


def clean_color(value, fallback=None):
    """Any #rrggbb (from the colour picker or typed; "#abc" is widened), else the fallback."""
    import re

    value = (value or "").strip().lower()
    if not value.startswith("#"):
        value = "#" + value
    if re.fullmatch(r"#[0-9a-f]{3}", value):
        value = "#" + "".join(c * 2 for c in value[1:])
    if re.fullmatch(r"#[0-9a-f]{6}", value):
        return value
    return fallback or COLORS[0][0]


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
    if color or district.pk is None:
        district.color = clean_color(color, district.color if district.pk else None)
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
        # A county taken out of the district takes its county coordinators with it.
        district.coordinators.filter(county__isnull=False).exclude(county_id__in=wanted).delete()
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


def add_coordinator(district, who="", title="", name="", callsign="", phone="", email="",
                    county="", vacant=False):  # fmt: skip
    """A linked account (who: callsign, username or email), or a standalone contact. With a
    county (one of the district's), that county's coordinator. Vacant: the post is empty;
    anyone given is who covers it (shown as the contact), and no one at all is fine."""
    county = (county or "").strip().upper()
    if county and not district.counties.filter(county_id=county).exists():
        raise DistrictProblem("That county isn't in this district.")
    title = " ".join((title or "").split())[:60] or (
        "County coordinator" if county else "Coordinator"
    )
    top = district.coordinators.order_by("-sort").values_list("sort", flat=True).first() or 0
    if who:
        user = _person(who)
        if district.coordinators.filter(user=user, county_id=county or None).exists():
            raise DistrictProblem(f"{user.display_name} is already a coordinator here.")
        return DistrictCoordinator.objects.create(
            district=district, user=user, title=title, county_id=county or None, sort=top + 1,
            vacant=bool(vacant),
        )  # fmt: skip
    name = " ".join((name or "").split())[:100]
    if not name and not vacant:
        raise DistrictProblem(
            "Give an account (callsign, username or email) or a name, or tick Vacant."
        )
    email = (email or "").strip()[:254]
    if email and "@" not in email:
        raise DistrictProblem("That email address doesn't look right.")
    return DistrictCoordinator.objects.create(
        district=district, title=title, name=name, callsign=(callsign or "").strip().upper()[:10],
        phone=(phone or "").strip()[:30], email=email, sort=top + 1, county_id=county or None,
        vacant=bool(vacant),
    )  # fmt: skip


# --- what people see ------------------------------------------------------------------------


def add_org_role(org, title, who="", name="", callsign="", phone="", email="", vacant=False):
    """An organization-level role with its own title (e.g. "Section Emergency Coordinator"):
    an account, a contact, or vacant (then anyone named covers it)."""
    title = " ".join((title or "").split())[:60]
    if not title:
        raise DistrictProblem("Give the role a title (e.g. Section Emergency Coordinator).")
    top = org.roles.order_by("-sort").values_list("sort", flat=True).first() or 0
    if who:
        return OrganizationRole.objects.create(organization=org, title=title, user=_person(who),
                                               vacant=bool(vacant), sort=top + 1)  # fmt: skip
    name = " ".join((name or "").split())[:100]
    if not name and not vacant:
        raise DistrictProblem(
            "Give an account (callsign, username or email) or a name, or tick Vacant."
        )
    email = (email or "").strip()[:254]
    if email and "@" not in email:
        raise DistrictProblem("That email address doesn't look right.")
    return OrganizationRole.objects.create(
        organization=org, title=title, name=name, callsign=(callsign or "").strip().upper()[:10],
        phone=(phone or "").strip()[:30], email=email, vacant=bool(vacant), sort=top + 1,
    )  # fmt: skip


def org_roles(org, contacts=False):
    out = []
    for r in org.roles.select_related("user"):
        row = {"title": r.title, "name": r.contact_name, "vacant": r.vacant}
        if contacts:
            row.update(phone=r.contact_phone, email=r.contact_email)
        out.append(row)
    return out


def set_vacant(coordinator, vacant):
    if not vacant and not (coordinator.user_id or coordinator.name):
        raise DistrictProblem(
            "Give it a person first (remove it and add them), or leave it vacant."
        )
    coordinator.vacant = bool(vacant)
    coordinator.save(update_fields=["vacant"])


def coordinators_in_order(district):
    """The district's own coordinators first, then each county's, by county name."""
    rows = district.coordinators.select_related("user", "county")
    return sorted(
        rows, key=lambda c: (c.county_id is not None, c.county.name if c.county_id else "", c.sort)
    )


def _coordinators(district, contacts):
    out = []
    for c in coordinators_in_order(district):
        # name: the person (a vacant post: who covers it, or ""); vacant says which.
        row = {"title": c.title, "name": c.contact_name, "vacant": c.vacant,
               "county": county_label(c.county) if c.county_id else ""}  # fmt: skip
        if contacts:
            row.update(phone=c.contact_phone, email=c.contact_email)
        out.append(row)
    return out


def org_feature(org, contacts=False):
    """The organization's whole area (its districts together) with its own roles."""
    from django.contrib.gis.db.models import Union

    from apps.core.mapdata import _geometry

    area = org.districts.filter(is_active=True, geom__isnull=False).aggregate(u=Union("geom"))["u"]
    if area is None:
        return {"type": "FeatureCollection", "features": []}
    return {"type": "FeatureCollection", "features": [{
        "type": "Feature",
        "geometry": _geometry(area, 0.005),
        "properties": {"level": "org", "name": org.name, "label": str(org),
                       "districts": org.districts.filter(is_active=True).count(),
                       "roles": org_roles(org, contacts)},
    }]}  # fmt: skip


def county_features(org, contacts=False):
    """Each county in the organization's districts, in its district's colour, with its
    county coordinators (else the district's, marked as such)."""
    from apps.core.mapdata import _geometry

    out = []
    for d in org.districts.filter(is_active=True):
        everyone = coordinators_in_order(d)
        district_level = [c for c in everyone if not c.county_id]
        for link in d.counties.select_related("county"):
            z = link.county
            if z.geom is None:
                continue
            here = [c for c in everyone if c.county_id == z.ugc]
            rows = here or district_level
            out.append({
                "type": "Feature",
                "geometry": _geometry(z.geom, 0.002),
                "properties": {
                    "level": "county", "name": county_label(z), "label": z.name or z.ugc,
                    "district": d.name, "code": d.code, "color": d.color,
                    "organization": str(org), "fallback": not here,
                    "coordinators": [_contact_row(c, contacts) for c in rows],
                },
            })  # fmt: skip
    return {"type": "FeatureCollection", "features": out}


def _contact_row(c, contacts):
    row = {"title": c.title, "name": c.contact_name, "vacant": c.vacant,
           "county": county_label(c.county) if getattr(c, "county_id", None) else ""}  # fmt: skip
    if contacts:
        row.update(phone=c.contact_phone, email=c.contact_email)
    return row


def features(org, contacts=False, level="district"):
    """An organization's districts as GeoJSON for the map (outlines simplified): level
    "district" (default), "org" (its whole area) or "county" (each county)."""
    if level == "org":
        return org_feature(org, contacts)
    if level == "county":
        return county_features(org, contacts)
    from apps.core.mapdata import _geometry

    out = []
    rows = org.districts.filter(is_active=True, geom__isnull=False).annotate(n=Count("counties"))
    for d in rows:
        out.append({
            "type": "Feature",
            "geometry": _geometry(d.geom, 0.003),
            "properties": {
                "level": "district", "id": d.pk, "name": d.name, "code": d.code,
                "color": d.color, "organization": str(org), "counties": d.n,
                "coordinators": [
                    r for r in _coordinators(d, contacts) if not r["county"]
                ],  # the district's own; county coordinators are on the Counties level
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
    """[(organization, roles, [(district, [county labels], coordinators)])] for the Districts
    page."""
    out = []
    for org in organizations_with_districts():
        rows = []
        for d in org.districts.filter(is_active=True).prefetch_related("counties__county"):
            counties = sorted(county_label(c.county) for c in d.counties.all())
            rows.append((d, counties, _coordinators(d, contacts)))
        out.append((org, org_roles(org, contacts), rows))
    return out


def geojson_text(data):
    return json.dumps(data, separators=(",", ":"))
