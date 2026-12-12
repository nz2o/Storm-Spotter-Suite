"""Checking a typed report location on the map before sending (FR-115)."""

import pytest
from django.contrib.gis.geos import Point

from apps.reports import config as report_config
from apps.reports import editing, geocode
from apps.reports import views as report_views
from apps.reports.models import SpotterReport
from apps.reports.validation import clean_report

from .test_report_edit import quiet, save, sent  # noqa: F401  (fixture)
from .test_reports import no_celery, payload, spotter  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
PLACE = {
    "mode": "cross_streets",
    "street1": "Hwy 31",
    "street2": "Main St",
    "city": "Pelham",
    "state": "AL",
}


def at(lat, lon, how):
    return {**PLACE, "point": {"lat": lat, "lon": lon, "how": how}}


@pytest.fixture
def lookups(monkeypatch):
    asked = []

    def fake(queries, remember=True):
        asked.append(queries)
        return (33.2857, -86.81, "census") if "Nowhere" not in queries[0] else None

    monkeypatch.setattr(geocode, "lookup", fake)
    monkeypatch.setattr(report_views, "_locate_allowed", lambda user: True)
    return asked


def test_locate_finds_the_typed_place(client, spotter, lookups):  # noqa: F811
    client.force_login(spotter)
    r = client.get("/report/locate/", PLACE)
    assert r.status_code == 200 and r.json() == {"found": True, "lat": 33.2857, "lon": -86.81}
    assert lookups[0][0] == "Hwy 31 & Main St, Pelham, AL"
    r = client.get(
        "/report/locate/", {"mode": "landmark", "landmark": "Nowhere", "city": "X", "state": "AL"}
    )
    assert r.json() == {"found": False}
    assert client.get("/report/locate/", {**PLACE, "state": "Alabama"}).status_code == 400
    assert client.get("/report/locate/", {**PLACE, "street2": ""}).status_code == 400


def test_locate_needs_a_reporter_and_a_geocoder(client, spotter, lookups):  # noqa: F811
    assert client.get("/report/locate/", PLACE).status_code == 403  # signed out
    client.force_login(spotter)
    report_config.save(geocoders="off")
    assert client.get("/report/locate/", PLACE).json() == {"found": False, "off": True}
    assert lookups == []


def test_locate_rate_limit(client, spotter, lookups, monkeypatch):  # noqa: F811
    monkeypatch.setattr(report_views, "_locate_allowed", lambda user: False)
    client.force_login(spotter)
    assert client.get("/report/locate/", PLACE).status_code == 429
    assert lookups == []


def test_kept_pin_is_approximate_and_moved_pin_is_theirs():
    found = clean_report(payload(location=at(33.28, -86.8, "found")))["fields"]
    assert found["location"] == Point(-86.8, 33.28, srid=4326)
    assert (found["location_source"], found["location_approximate"]) == ("geocoded", True)
    assert (
        found["geocode_status"] == "found"
        and found["location_text"] == "Hwy 31 & Main St, Pelham AL"
    )
    pinned = clean_report(payload(location=at(33.29, -86.79, "pinned")))["fields"]
    assert (pinned["location_source"], pinned["location_approximate"]) == ("map_tap", False)
    assert pinned["geocode_status"] == "not_needed"
    for bad in ({"lat": 99, "lon": 0, "how": "found"}, {"lat": 1, "lon": 1, "how": "guess"}, "x"):
        f = clean_report(payload(location={**PLACE, "point": bad}))["fields"]
        assert f["location"] is None and f["geocode_status"] == "pending"


def test_sent_with_a_pin_skips_the_later_lookup(client, spotter):  # noqa: F811
    report = sent(client, spotter, location=at(33.29, -86.79, "pinned"))
    assert report.location == Point(-86.79, 33.29, srid=4326)
    assert report.location_source == "map_tap" and not report.location_approximate
    assert geocode.geocode_report(report) == "not_needed"  # nothing to look up afterwards
    assert report.location_text == "Hwy 31 & Main St, Pelham AL"


def test_edit_form_shows_the_pin_and_moving_it_sticks(client, spotter):  # noqa: F811
    report = sent(client, spotter, location=at(33.28, -86.8, "found"))
    item = editing.item_for(report)
    assert item["location"]["point"] == at(33.28, -86.8, "found")["point"]
    assert editing.apply_edit(report, spotter, item) is None  # round trip changes nothing
    moved = at(33.3, -86.7, "pinned")
    assert save(client, report, payload(location=moved, notes="moved")).status_code == 200
    report.refresh_from_db()
    assert report.location == Point(-86.7, 33.3, srid=4326)
    assert report.location_source == "map_tap" and not report.location_approximate
    assert editing.item_for(report)["location"]["point"]["how"] == "pinned"


def test_report_page_has_the_lookup(client, spotter):  # noqa: F811
    client.force_login(spotter)
    page = client.get("/report/").content.decode()
    assert '"locateUrl": "/report/locate/"' in page and 'id="loc-lookup"' in page
    assert SpotterReport.objects.count() == 0


def test_lookup_limit_is_set_in_config_and_hits_are_counted(client, spotter, monkeypatch):  # noqa: F811
    from apps.core import limits
    from apps.core.models import RateLimitHit

    monkeypatch.setattr(geocode, "lookup", lambda queries, remember=True: (33.2, -86.8, "census"))
    report_config.save(lookups_per_minute=2)
    client.force_login(spotter)
    codes = [client.get("/report/locate/", PLACE).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    hit = RateLimitHit.objects.get(side="site", name="report_locate")
    assert hit.hits == 1 and hit.last_detail == spotter.username
    row = next(r for r in limits.summary() if r["name"] == "report_locate")
    assert row["counts"] == [1, 1, 1] and row["last_at"]
    report_config.save(lookups_per_minute=0)  # out of range: back to the default
    assert report_config.get()["lookups_per_minute"] == 30
