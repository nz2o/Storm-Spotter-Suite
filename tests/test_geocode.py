"""Geocoding typed report locations, then relaying to Slack."""

import httpx
import pytest
import respx

from apps.reports import config, geocode, tasks
from apps.reports.models import SpotterReport

from .test_reports import payload, post, spotter  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
CENSUS = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
LANDMARK = {
    "mode": "landmark",
    "landmark": "Oak Mountain State Park",
    "city": "Pelham",
    "state": "AL",
}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(geocode, "_nominatim_turn", lambda: None)


@pytest.fixture
def report(client, spotter):  # noqa: F811
    client.force_login(spotter)
    assert post(client, payload(location=LANDMARK)).status_code == 201
    return SpotterReport.objects.get()


def census_hit(lat, lon):
    return {"result": {"addressMatches": [{"coordinates": {"x": lon, "y": lat}}]}}


@respx.mock
def test_census_hit(report):
    respx.get(CENSUS).mock(return_value=httpx.Response(200, json=census_hit(33.33, -86.78)))
    assert geocode.geocode_report(report) == "found"
    report.refresh_from_db()
    assert report.location_approximate and report.location_source == "geocoded"
    assert (round(report.location.y, 2), round(report.location.x, 2)) == (33.33, -86.78)


@respx.mock
def test_census_miss_then_nominatim(report):
    census = respx.get(CENSUS).mock(
        return_value=httpx.Response(200, json={"result": {"addressMatches": []}})
    )
    nom = respx.get(NOMINATIM).mock(
        return_value=httpx.Response(200, json=[{"lat": "33.31", "lon": "-86.75"}])
    )
    assert geocode.geocode_report(report) == "found"
    assert census.called and nom.called
    assert "Oak Mountain State Park, Pelham, AL" in str(nom.calls[0].request.url).replace(
        "+", " "
    ).replace("%2C", ",")
    assert "storm-spotter-suite" in nom.calls[0].request.headers["User-Agent"]


@respx.mock
def test_nothing_found_keeps_the_report(report, monkeypatch):
    respx.get(CENSUS).mock(
        return_value=httpx.Response(200, json={"result": {"addressMatches": []}})
    )
    respx.get(NOMINATIM).mock(return_value=httpx.Response(200, json=[]))
    relayed = []
    from apps.slack import tasks as slack_tasks

    monkeypatch.setattr(slack_tasks.relay_spotter_report, "delay", lambda pk: relayed.append(pk))
    assert tasks.geocode_then_relay(report.pk) == "not_found"
    report.refresh_from_db()
    assert report.location is None and report.geocode_status == "not_found"
    assert relayed == [report.pk]  # Slack still gets it, once


@respx.mock
def test_provider_error_tries_the_next(report):
    respx.get(CENSUS).mock(return_value=httpx.Response(500))
    respx.get(NOMINATIM).mock(
        return_value=httpx.Response(200, json=[{"lat": "33.3", "lon": "-86.7"}])
    )
    assert geocode.geocode_report(report) == "found"


def test_off(report, admin_user):
    config.save("off", "America/Chicago", admin_user)
    assert geocode.geocode_report(report) == "off"


def test_cross_streets_queries():
    r = SpotterReport(
        location_mode="cross_streets",
        location_street1="Hwy 31",
        location_street2="Main St",
        location_city="Pelham",
        location_state="AL",
    )
    assert geocode.queries(r) == ["Hwy 31 & Main St, Pelham, AL", "Hwy 31 and Main St, Pelham, AL"]


def test_pin_reports_relay_straight_away(client, spotter, monkeypatch):  # noqa: F811
    from apps.slack import tasks as slack_tasks

    sent, geocoded = [], []
    monkeypatch.setattr(slack_tasks.relay_spotter_report, "delay", lambda pk: sent.append(pk))
    monkeypatch.setattr(tasks.geocode_then_relay, "delay", lambda pk: geocoded.append(pk))
    client.force_login(spotter)
    post(client, payload())
    post(client, payload(location=LANDMARK))
    pin, typed = SpotterReport.objects.order_by("id")
    tasks.after_submit(pin)
    tasks.after_submit(typed)
    assert sent == [pin.pk] and geocoded == [typed.pk]


@pytest.mark.urls("spotter.urls_admin")
def test_config_reports_page(admin_client):
    page = admin_client.get("/config/reports/").content.decode()
    assert "Look up typed locations with" in page and "Default time zone" in page
    response = admin_client.post(
        "/config/reports/", {"geocoders": "nominatim", "default_tz": "America/Denver"}
    )
    assert response.status_code == 302
    cfg = config.get()
    assert (cfg["geocoders"], cfg["default_tz"]) == ("nominatim", "America/Denver")
    assert config.geocoders() == ["nominatim"]
