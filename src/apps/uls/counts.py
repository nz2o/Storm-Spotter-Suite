"""Active licenses counted by county and by district (owner request 2026-12-18): amateur and
GMRS in separate columns.

- A license counts in the county its location falls in (area_county, set when the boundaries
  are loaded and after each geocoding run). So only licenses that have been placed count: the
  geocoded states. PO boxes count in their ZIP code centre's county.
- Districts are made of NWS county zones (UGC "TNC037": state, "C", the county's 3-digit FIPS
  code); a Census county's GEOID is the state's FIPS code and the same 3 digits, and its
  boundary row has the state's letters. So a zone matches the county with the same state
  letters and last 3 digits. (Connecticut's NWS zones are its old counties, while the Census
  now uses planning regions: those don't match, and are reported as unmatched.)
- Only active licenses are held (the FCC's status A), so counting what's held is counting
  active licenses.
"""

import csv
import io

from django.db import connection

from .models import Area, License

COUNTY_SQL = """
SELECT a.code, a.name, a.state,
       count(*) FILTER (WHERE l.service = 'amateur'),
       count(*) FILTER (WHERE l.service = 'gmrs')
FROM uls_license l
JOIN uls_area a ON a.kind = 'county' AND a.code = l.area_county
WHERE l.area_county <> ''{where}
GROUP BY a.code, a.name, a.state
"""


def by_county(state=""):
    """[{code, name, state, amateur, gmrs, total}] for counties with any licenses placed in
    them, by state then name."""
    where, params = "", {}
    if state:
        where, params = " AND a.state = %(state)s", {"state": state}
    with connection.cursor() as cursor:
        cursor.execute(COUNTY_SQL.format(where=where), params)
        rows = [
            {"code": code, "name": name.removesuffix(f", {st}"), "state": st,
             "amateur": am, "gmrs": gm,
             "total": am + gm}
            for code, name, st, am, gm in cursor.fetchall()
        ]  # fmt: skip
    rows.sort(key=lambda r: (r["state"], r["name"]))
    return rows


def _zone_key(ugc):
    """("TN", "037") for "TNC037"; None for anything that isn't a county zone."""
    ugc = (ugc or "").upper()
    if len(ugc) == 6 and ugc[2] == "C" and ugc[3:].isdigit():
        return ugc[:2], ugc[3:]
    return None


def by_district(organization=None):
    """[{organization, districts: [{district, counties: [...], amateur, gmrs, total,
    unmatched}], amateur, gmrs, total}] for each active organization with active districts.
    A county row: {ugc, name, amateur, gmrs, total, matched}."""
    from apps.nets.models import District, DistrictCounty

    counties = {(r["state"], r["code"][-3:]): r for r in by_county()}
    known = {
        (state, code[-3:])
        for state, code in Area.objects.filter(kind="county").values_list("state", "code")
    }
    districts = District.objects.filter(is_active=True, organization__is_active=True)
    if organization:
        districts = districts.filter(organization=organization)
    districts = list(districts.select_related("organization").order_by(
        "organization__name", "sort", "name"
    ))  # fmt: skip
    members = {}
    for dc in (
        DistrictCounty.objects.filter(district__in=districts)
        .select_related("county")
        .order_by("county__name")
    ):
        members.setdefault(dc.district_id, []).append(dc.county)
    out, by_org = [], {}
    for d in districts:
        rows = []
        for zone in members.get(d.id, []):
            key = _zone_key(zone.ugc)
            found = counties.get(key) if key else None
            rows.append({
                "ugc": zone.ugc, "name": f"{zone.name}, {zone.state}".strip(", "),
                "amateur": found["amateur"] if found else 0,
                "gmrs": found["gmrs"] if found else 0,
                "total": found["total"] if found else 0,
                "matched": key in known,
            })  # fmt: skip
        entry = {
            "district": d, "counties": rows,
            "amateur": sum(r["amateur"] for r in rows), "gmrs": sum(r["gmrs"] for r in rows),
            "total": sum(r["total"] for r in rows),
            "unmatched": sum(1 for r in rows if not r["matched"]),
        }  # fmt: skip
        org = by_org.get(d.organization_id)
        if org is None:
            org = by_org[d.organization_id] = {
                "organization": d.organization, "districts": [], "amateur": 0, "gmrs": 0,
                "total": 0,
            }  # fmt: skip
            out.append(org)
        org["districts"].append(entry)
        for k in ("amateur", "gmrs", "total"):
            org[k] += entry[k]
    return out


def coverage(state=""):
    """(placed in a county, held) for the state (or everywhere): how much the counts cover."""
    query = License.objects.all()
    if state:
        query = query.filter(state=state)
    held = query.count()
    placed = query.exclude(area_county="").exclude(area_county__isnull=True).count()
    return placed, held


def to_csv(by, state="", organization=None):
    from apps.reports.log import safe_cell  # text a spreadsheet would run as a formula

    out = io.StringIO()
    writer = csv.writer(out)

    def row(*cells):
        writer.writerow([safe_cell(c) for c in cells])

    if by == "county":
        row("County", "State", "FIPS", "Amateur", "GMRS", "Total")
        for r in by_county(state):
            row(r["name"], r["state"], r["code"], r["amateur"], r["gmrs"], r["total"])
        return out.getvalue()
    row("Organization", "District", "County", "UGC", "Amateur", "GMRS", "Total")
    for g in by_district(organization):
        for d in g["districts"]:
            org, name = g["organization"].name, d["district"].name
            row(org, name, "(all)", "", d["amateur"], d["gmrs"], d["total"])
            for c in d["counties"]:
                row(org, name, c["name"], c["ugc"], c["amateur"], c["gmrs"], c["total"])
    return out.getvalue()
