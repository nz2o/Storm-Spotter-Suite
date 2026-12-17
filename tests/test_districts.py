"""Coordination districts (FR-76 to FR-78; owner request 2026-12-16)."""

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon

from apps.alerts.models import Office, Zone
from apps.nets import districts
from apps.nets.districts import DistrictProblem
from apps.nets.models import District, DistrictCounty, Organization
from apps.placefiles.parse import parse

from .test_nets import person

pytestmark = pytest.mark.django_db


def square(x, y):
    return MultiPolygon(Polygon(((x, y), (x + 0.5, y), (x + 0.5, y + 0.5), (x, y + 0.5), (x, y))),
                        srid=4326)  # fmt: skip


@pytest.fixture
def area():
    Office.objects.create(code="BMX", name="Birmingham", is_selected=True)
    for n, (ugc, name) in enumerate([("ALC073", "Jefferson"), ("ALC117", "Shelby"),
                                     ("ALC009", "Blount"), ("ALC115", "St. Clair")]):  # fmt: skip
        Zone.objects.create(ugc=ugc, name=name, zone_type="county", state="AL", cwa="BMX",
                            geom=square(-87 + n * 0.5, 33))  # fmt: skip
    ares = Organization.objects.create(name="County ARES", short_name="ARES")
    club = Organization.objects.create(name="Shelby Radio Club")
    return ares, club


def test_districts_per_organization_one_county_each(area, django_capture_on_commit_callbacks):
    ares, club = area
    boss = person("boss", "K4BOS")
    north = districts.save_district(ares, boss, "North", "D1", color="#f87171")
    south = districts.save_district(ares, boss, "South", "D2")
    with pytest.raises(DistrictProblem, match="already has"):
        districts.save_district(ares, boss, "north")
    with django_capture_on_commit_callbacks(execute=True):
        districts.set_counties(north, ["ALC073", "ALC009", "XXC999"])
    north.refresh_from_db()
    assert set(north.counties.values_list("county_id", flat=True)) == {"ALC073", "ALC009"}
    assert north.geom is not None and north.geom.num_geom == 2  # the union, drawn after saving
    with pytest.raises(DistrictProblem, match="Jefferson, AL \\(North\\)"):
        districts.set_counties(south, ["ALC073", "ALC117"])  # Jefferson is North's
    assert not south.counties.exists()
    # Another organization carves the same counties its own way (FR-77).
    whole = districts.save_district(club, boss, "Everything")
    districts.set_counties(whole, ["ALC073", "ALC117", "ALC009", "ALC115"])
    assert DistrictCounty.objects.filter(county_id="ALC073").count() == 2
    districts.set_counties(north, ["ALC009"])  # Jefferson freed
    districts.set_counties(south, ["ALC073"])
    assert south.counties.get().county_id == "ALC073"


def test_coordinators_account_or_contact(area):
    ares, _ = area
    d = districts.save_district(ares, None, "North")
    pat = person("pat", "KD4PAT")
    c = districts.add_coordinator(d, who="kd4pat", title="District coordinator")
    assert c.user == pat and c.contact_email == "pat@example.org"
    with pytest.raises(DistrictProblem, match="already"):
        districts.add_coordinator(d, who="KD4PAT")
    with pytest.raises(DistrictProblem, match="No approved account"):
        districts.add_coordinator(d, who="NOBODY")
    lee = districts.add_coordinator(d, title="Assistant", name="Lee Ham", callsign="n4lee",
                                    phone="205-555-0100", email="lee@example.org")  # fmt: skip
    assert lee.display_name == "Lee Ham (N4LEE)" and lee.contact_phone == "205-555-0100"
    with pytest.raises(DistrictProblem):
        districts.add_coordinator(d, title="Assistant")  # neither account nor name


def test_map_and_page_hide_contacts_from_the_public(client, area):
    ares, _ = area
    d = districts.save_district(ares, None, "North", "D1")
    districts.set_counties(d, ["ALC073"])
    districts.refresh_shape(d.pk)
    districts.add_coordinator(d, name="Lee Ham", phone="205-555-0100", email="lee@example.org")
    data = client.get(f"/map/districts/{ares.pk}.geojson").json()
    c = data["features"][0]["properties"]["coordinators"][0]
    assert c == {"title": "Coordinator", "name": "Lee Ham", "county": "", "vacant": False}
    assert client.get("/districts/").status_code == 302
    client.force_login(person("pat", "KD4PAT"))
    c = client.get(f"/map/districts/{ares.pk}.geojson").json()["features"][0]["properties"][
        "coordinators"
    ][0]
    assert c["phone"] == "205-555-0100" and c["email"] == "lee@example.org"
    page = client.get("/districts/").content.decode()
    assert "North" in page and "Jefferson, AL" in page and "tel:205-555-0100" in page
    home = client.get("/").content.decode()
    assert '"districts"' in home and '"name": "ARES"' in home


def test_gr_feeds_organizations_districts_counties(client, area):
    from apps.placefiles import config

    ares, club = area
    districts.add_org_role(ares, "Section Emergency Coordinator", name="Sam Section")
    districts.add_org_role(ares, "Public information officer", vacant=True, name="Sam Section")
    d = districts.save_district(ares, None, "North", "D1", color="#34d399")
    districts.set_counties(d, ["ALC073", "ALC117"])
    districts.refresh_shape(d.pk)
    districts.add_coordinator(d, name="Dee District", title="District EC", phone="205-555-0100")
    districts.add_coordinator(d, county="ALC073", name="Jo Jefferson", title="EC")
    other = districts.save_district(club, None, "All")
    districts.set_counties(other, ["ALC009"])
    districts.refresh_shape(other.pk)
    config.save(feed_access="open")

    def get(url):
        r = client.get(url)
        text = r.content.decode()
        assert r.status_code == 200 and parse(text)["skipped"] == 0, url
        return text

    text = get("/gr/organizations.txt")
    assert "Section Emergency Coordinator: Sam Section" in text
    assert "Public information officer: Vacant (contact: Sam Section)" in text
    assert '"ARES"' in text and '"Shelby Radio Club"' in text
    text = get("/gr/districts.txt")
    assert "District EC: Dee District" in text and "Jo Jefferson" not in text  # district's own
    assert "Color: 52 211 153" in text and '"D1"' in text and "205-555-0100" not in text
    text = get("/gr/counties.txt")
    assert "Jefferson County, AL" in text and "EC: Jo Jefferson" in text
    assert "Shelby County, AL" in text and "No county coordinator" in text
    assert "District District EC: Dee District" in text  # Shelby falls back to the district's
    text = get(f"/gr/counties.txt?org={club.pk}")
    assert "Blount County" in text and "Jefferson County" not in text


def test_org_roles_on_the_page(client, area):
    ares, _ = area
    d = districts.save_district(ares, None, "North")
    districts.set_counties(d, ["ALC073"])
    role = districts.add_org_role(ares, "Section Emergency Coordinator", name="Sam Section",
                                  phone="205-555-0111")  # fmt: skip
    with pytest.raises(DistrictProblem, match="title"):
        districts.add_org_role(ares, "", name="x")
    client.force_login(person("pat", "KD4PAT"))
    page = client.get("/districts/").content.decode()
    assert "Section Emergency Coordinator:</b> Sam Section" in page and "tel:205-555-0111" in page
    districts.set_vacant(role, True)
    assert "<i>Vacant</i>, contact Sam Section" in client.get("/districts/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_config_pages(admin_client, area):
    ares, club = area
    page = admin_client.get(f"/config/districts/?org={ares.pk}").content.decode()
    assert "County ARES" in page and "Add district" in page
    r = admin_client.post("/config/districts/", {"org": ares.pk, "name": "North", "code": "D1"})
    d = District.objects.get(name="North")
    assert r.url == f"/config/districts/{d.pk}/"
    page = admin_client.get(r.url).content.decode()
    assert "Jefferson, AL" in page and "Save counties" in page
    admin_client.post(r.url, {"action": "counties", "county": ["ALC073", "ALC117"]})
    assert d.counties.count() == 2
    admin_client.post(r.url, {"action": "coordinator", "name": "Lee Ham", "title": "Coordinator"})
    assert d.coordinators.get().name == "Lee Ham"
    other = District.objects.create(organization=ares, name="South")
    page = admin_client.get(f"/config/districts/{other.pk}/").content.decode()
    assert "(North)" in page  # Jefferson and Shelby shown as taken
    admin_client.post(r.url, {"action": "delete"})
    assert not District.objects.filter(pk=d.pk).exists()


@pytest.mark.urls("spotter.urls_admin")
def test_org_roles_in_config(admin_client, area):
    ares, _ = area
    url = f"/config/districts/organizations/{ares.pk}/roles/"
    admin_client.post(
        url, {"action": "add", "title": "Section Emergency Coordinator", "vacant": "1"}
    )
    role = ares.roles.get()
    assert role.vacant and role.display_name == "Vacant"
    page = admin_client.get(f"/config/districts/?org={ares.pk}").content.decode()
    assert "Section Emergency Coordinator" in page and 'id="roles"' in page
    admin_client.post(url, {"action": "remove", "role": role.pk})
    assert not ares.roles.exists()


@pytest.mark.urls("spotter.urls_admin")
def test_organizations_in_config(admin_client, area):
    ares, club = area
    page = admin_client.get("/config/districts/").content.decode()
    assert 'id="organizations"' in page and "Shelby Radio Club" in page
    admin_client.post("/config/districts/organizations/",
                      {"action": "add", "name": "Jefferson EMA", "short_name": "JEMA"})  # fmt: skip
    org = Organization.objects.get(name="Jefferson EMA")
    assert org.is_active and org.short_name == "JEMA"
    admin_client.post("/config/districts/organizations/",
                      {"action": "add", "name": "jefferson ema"})  # fmt: skip
    assert Organization.objects.filter(name__iexact="jefferson ema").count() == 1  # no duplicate
    admin_client.post("/config/districts/organizations/", {
        "action": "save", "org": org.pk, "name": "Jefferson County EMA", "short_name": "JEMA",
        "notes": "County EMA net",
    })  # fmt: skip
    org.refresh_from_db()
    assert org.name == "Jefferson County EMA" and not org.is_active  # unticked: hidden
    admin_client.post("/config/districts/organizations/", {"action": "delete", "org": org.pk})
    assert not Organization.objects.filter(pk=org.pk).exists()


@pytest.mark.urls("spotter.urls_admin")
def test_administrator_role_can_use_data_admin(client):
    """An administrator who isn't a superuser (e.g. signed in with Slack) gets every
    model permission, so Data admin works (owner report 2026-12-16)."""
    from apps.accounts import approval

    boss = person("boss", "K4BOS")
    approval.set_site_role(boss, None, "administrator")
    boss.refresh_from_db()
    assert boss.is_staff and not boss.is_superuser
    client.force_login(boss)
    assert client.get("/").status_code == 200
    assert client.get("/nets/organization/").status_code == 200
    assert client.get("/nets/organization/add/").status_code == 200
    assert boss.has_perm("nets.delete_organization")
    plain = person("sam", "KD4SAM")
    assert not plain.has_perm("nets.view_organization")


def test_any_hex_colour(area):
    ares, _ = area
    d = districts.save_district(ares, None, "North", color="#123ABC")
    assert d.color == "#123abc"
    d = districts.save_district(ares, None, "North", color="abc", district=d)
    assert d.color == "#aabbcc"  # short form widened, # added
    d = districts.save_district(ares, None, "North", color="not a colour", district=d)
    assert d.color == "#aabbcc"  # a bad value keeps the one it had
    assert districts.save_district(ares, None, "South", color="").color == "#7cc4fa"


def test_county_coordinators(client, area):
    ares, club = area
    d = districts.save_district(ares, None, "North", "D1")
    districts.set_counties(d, ["ALC073", "ALC117"])
    districts.refresh_shape(d.pk)
    districts.add_coordinator(d, name="Dee District", title="District EC")
    jeff = districts.add_coordinator(d, name="Jo Jefferson", county="alc073")
    assert jeff.county_id == "ALC073" and jeff.title == "County coordinator"
    with pytest.raises(DistrictProblem, match="isn't in this district"):
        districts.add_coordinator(d, name="Bo Blount", county="ALC009")
    # Another organization's coordinator for the same county.
    other = districts.save_district(club, None, "All")
    districts.set_counties(other, ["ALC073"])
    districts.add_coordinator(other, name="Cy Club", county="ALC073")
    districts.refresh_shape(d.pk)
    client.force_login(person("pat", "KD4PAT"))
    url = f"/map/districts/{ares.pk}.geojson"
    coords = client.get(url).json()["features"][0]["properties"]["coordinators"]
    assert [c["name"] for c in coords] == ["Dee District"]  # districts: their own coordinators
    counties = {f["properties"]["name"]: f["properties"]
                for f in client.get(url, {"level": "county"}).json()["features"]}  # fmt: skip
    assert [c["name"] for c in counties["Jefferson, AL"]["coordinators"]] == ["Jo Jefferson"]
    shelby = counties["Shelby, AL"]  # no county coordinator: the district's, marked
    assert shelby["fallback"] and [c["name"] for c in shelby["coordinators"]] == ["Dee District"]
    org = client.get(url, {"level": "org"}).json()["features"]
    assert len(org) == 1 and org[0]["properties"]["districts"] == 1
    assert "Jefferson, AL" in client.get("/districts/").content.decode()
    # Taking the county out of the district removes its coordinator.
    districts.set_counties(d, ["ALC117"])
    assert not d.coordinators.filter(name="Jo Jefferson").exists()
    assert other.coordinators.filter(name="Cy Club").exists()


def test_vacant_posts_still_show_who_covers_them(client, area):
    ares, _ = area
    d = districts.save_district(ares, None, "North", "D1")
    districts.set_counties(d, ["ALC073", "ALC117"])
    districts.refresh_shape(d.pk)
    empty = districts.add_coordinator(d, county="ALC117", vacant=True)
    covered = districts.add_coordinator(d, county="ALC073", vacant=True, name="Dee District",
                                        callsign="kd4dee", phone="205-555-0199")  # fmt: skip
    assert empty.display_name == "Vacant"
    assert covered.display_name == "Vacant (contact: Dee District (KD4DEE))"
    with pytest.raises(DistrictProblem, match="Vacant"):
        districts.add_coordinator(d)  # neither a person nor vacant
    with pytest.raises(DistrictProblem):
        districts.set_vacant(empty, False)  # nobody to fill it with
    client.force_login(person("pat", "KD4PAT"))
    feats = client.get(f"/map/districts/{ares.pk}.geojson", {"level": "county"}).json()["features"]
    by_county = {f["properties"]["name"]: f["properties"]["coordinators"][0] for f in feats}
    assert (
        by_county["Jefferson, AL"]["vacant"]
        and by_county["Jefferson, AL"]["phone"] == "205-555-0199"
    )
    shelby = by_county["Shelby, AL"]
    assert shelby["vacant"] and shelby["name"] == "" and shelby["title"] == "County coordinator"
    page = client.get("/districts/").content.decode()
    assert "<i>Vacant</i>, contact Dee District (KD4DEE)" in page
    districts.set_vacant(covered, False)
    covered.refresh_from_db()
    assert not covered.vacant and covered.display_name == "Dee District (KD4DEE)"
