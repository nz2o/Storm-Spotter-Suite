"""The structured storm report: sources, location methods, local time, observation groups,
casualty privacy, and the headline that drives the map and Slack."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from importlib import import_module

import pytest
from django.apps import apps as django_apps
from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.core.mapdata import item_feature
from apps.reports import feed
from apps.reports import observations as O
from apps.reports.models import CasualtyReport, HazardType, Observation, SpotterReport
from apps.reports.validation import Invalid, clean_report
from apps.slack import blocks as msg

from .test_reports import local_now, payload, post, spotter  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def errors_for(**overrides):
    with pytest.raises(Invalid) as exc:
        clean_report(payload(**overrides))
    return exc.value.errors


# --- source --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "field"),
    [
        ({"type": "ham"}, "source_callsign"),
        ({"type": "ham", "callsign": "!!"}, "source_callsign"),
        ({"type": "public"}, "source_name"),
        ({"type": "spotter"}, "source_name"),
        ({"type": "social"}, "source_url"),
        ({"type": "social", "url": "javascript:alert(1)"}, "source_url"),
        ({"type": "public", "name": "Pat", "phone": "12"}, "source_phone"),
        ({"type": "rumour"}, "source"),
    ],
)
def test_source_requirements(source, field):
    assert field in errors_for(source=source)


def test_sources_that_pass():
    ham = clean_report(
        payload(source={"type": "ham", "callsign": "n4xyz", "phone": "205-555-0100"})
    )
    f = ham["fields"]
    assert (f["source"], f["source_callsign"], f["source_phone"]) == (
        "ham",
        "N4XYZ",
        "+12055550100",
    )
    social = clean_report(
        payload(source={"type": "social", "url": "https://x.example/p/1", "comment": "video"})
    )["fields"]
    assert social["source_url"] == "https://x.example/p/1" and social["source_comment"] == "video"
    # Fields that don't belong to the chosen source are dropped.
    ema = clean_report(payload(source={"type": "ema", "name": "Someone"}))["fields"]
    assert ema["source_name"] == ""


# --- location ------------------------------------------------------------------------------


def test_text_locations():
    cross = clean_report(
        payload(
            location={
                "mode": "cross_streets",
                "street1": "Hwy 31",
                "street2": "Main St",
                "city": "Pelham",
                "state": "al",
                "lat": 1,
                "lon": 1,  # ignored: one method only
            }
        )
    )["fields"]
    assert cross["location"] is None and cross["geocode_status"] == "pending"
    assert cross["location_text"] == "Hwy 31 & Main St, Pelham AL"
    errs = errors_for(
        location={"mode": "cross_streets", "street1": "Hwy 31", "city": "", "state": "Alabama"}
    )
    assert {"location_streets", "location_city", "location_state"} <= set(errs)
    assert "location_landmark" in errors_for(
        location={"mode": "landmark", "city": "Pelham", "state": "AL"}
    )


# --- time ----------------------------------------------------------------------------------


def test_local_time_is_converted_to_utc():
    now = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
    # 1 Nov 2026 01:30 Central is ambiguous (DST ends at 02:00): first occurrence = CDT.
    data = payload(observed_local="2026-11-01T01:30", time_zone="America/Chicago")
    fields = clean_report(data, now=now)["fields"]
    assert fields["observed_at"] == datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    assert fields["observed_tz"] == "America/Chicago"
    winter = clean_report(payload(observed_local="2026-11-02T05:00"), now=now)["fields"]
    assert winter["observed_at"] == datetime(2026, 11, 2, 11, 0, tzinfo=UTC)  # CST = UTC-6


def test_unknown_zone_falls_back_to_the_profile(spotter):  # noqa: F811
    spotter.time_zone = "America/Denver"
    spotter.save()
    now = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    fields = clean_report(
        payload(observed_local="2026-12-01T10:00", time_zone="Mars/Olympus"), user=spotter, now=now
    )["fields"]
    assert fields["observed_tz"] == "America/Denver"
    assert fields["observed_at"] == datetime(2026, 12, 1, 17, 0, tzinfo=UTC)


# --- what happened -------------------------------------------------------------------------


def test_one_rotation_kind_only():
    errs = errors_for(observations=[{"kind": "tornado"}, {"kind": "funnel"}])
    assert "obs_rotation" in errs


@pytest.mark.parametrize(
    ("obs", "field"),
    [
        ({"kind": "damage_wind"}, "obs_damage_wind"),  # description required
        ({"kind": "wind", "method": "estimated", "beaufort": "8"}, "obs_wind"),  # not severe
        (
            {
                "kind": "wind",
                "method": "measured",
                "value": "45",
                "qualifier": "gust",
                "detail": "vehicle",
            },
            "obs_wind",
        ),
        (
            {"kind": "wind", "method": "measured", "value": "70", "qualifier": "gust"},
            "obs_wind",
        ),  # device
        ({"kind": "flooding"}, "obs_flooding"),
        ({"kind": "hail", "method": "chart", "detail": "bowling_ball"}, "obs_hail"),
    ],
)
def test_severe_rules(obs, field):
    assert field in errors_for(observations=[obs])


@pytest.mark.parametrize(
    ("obs", "field"),
    [
        ({"kind": "wind_nonsevere", "method": "estimated", "beaufort": "10"}, "obs_wind_nonsevere"),
        (
            {
                "kind": "wind_nonsevere",
                "method": "measured",
                "value": "60",
                "qualifier": "gust",
                "detail": "vehicle",
            },
            "obs_wind_nonsevere",
        ),
        ({"kind": "lightning"}, "obs_lightning"),
        ({"kind": "lightning_damage"}, "obs_lightning_damage"),
        ({"kind": "temperature"}, "obs_temperature"),
        ({"kind": "rain", "value": "2"}, "obs_rain"),
    ],
)
def test_non_severe_rules(obs, field):
    assert field in errors_for(category="non_severe", observations=[obs])


def test_misc_rules():
    assert "obs_other" in errors_for(category="misc", observations=[{"kind": "other"}])
    assert "obs_power_outage" in errors_for(
        category="misc", observations=[{"kind": "power_outage"}]
    )
    ok = clean_report(payload(category="misc", observations=[{"kind": "wreck"}]))
    assert ok["observations"][0]["kind"] == "wreck"


def test_full_severe_report_saves_and_headlines(client, spotter):  # noqa: F811
    client.force_login(spotter)
    obs = [
        {"kind": "tornado"},
        {"kind": "hail", "method": "chart", "detail": "golf_ball"},
        {"kind": "wind", "method": "estimated", "beaufort": "11"},
        {"kind": "damage_wind", "description": "Roof off a barn"},
    ]
    casualties = {"injuries": "1", "fatalities": "0", "notes": "one person cut by glass"}
    assert post(client, payload(observations=obs, casualties=casualties)).status_code == 201
    report = SpotterReport.objects.get()
    assert report.hazard_id == "tornado_funnel"
    assert report.observations.count() == 4
    assert report.casualties.injuries == 1 and report.casualties.notes == "one person cut by glass"
    code, _mag, title = O.headline(report.category, list(report.observations.all()))
    assert title == "TORNADO + HAIL 1.75 in + DAMAGING WIND + 1 more"

    # Casualties never leave the database: not in Slack, the feed or the map.
    text, blocks = msg.spotter_report_message(report)
    flat = json.dumps(blocks) + text
    assert "glass" not in flat and "injur" not in flat.lower()
    item = feed.spotter_item(report)
    assert "glass" not in json.dumps(item_feature(item), default=str)
    assert "Roof off a barn" in flat and "Beaufort 11" in flat


def test_non_severe_report_headline(client, spotter):  # noqa: F811
    client.force_login(spotter)
    obs = [
        {"kind": "rain", "value": "1.5", "detail": "1h"},
        {"kind": "temperature", "value": "98", "value2": "107", "qualifier": "heat_index"},
    ]
    assert (
        post(
            client, payload(category="non_severe", observations=obs, casualties={"injuries": "3"})
        ).status_code
        == 201
    )
    report = SpotterReport.objects.get()
    assert report.hazard_id == "non_severe"
    assert not CasualtyReport.objects.exists()  # only severe reports carry casualties
    lines = [O.describe(o) for o in report.observations.all()]
    assert "Rain, 1.5 in in 1 hour" in lines
    assert "Temperature 98°F, heat index 107°F" in lines


# --- Slack: source and place --------------------------------------------------------------


def test_slack_hides_third_party_contact(client, spotter):  # noqa: F811
    client.force_login(spotter)
    src = {"type": "public", "name": "Jane Neighbor", "phone": "205-555-0199"}
    assert post(client, payload(source=src)).status_code == 201
    text, blocks = msg.spotter_report_message(SpotterReport.objects.get())
    flat = json.dumps(blocks) + text
    assert "Jane" not in flat and "555" not in flat
    assert "Source: 3rd party (public)" in flat


def test_slack_place_for_typed_location(client, spotter):  # noqa: F811
    client.force_login(spotter)
    loc = {
        "mode": "landmark",
        "landmark": "Oak Mountain State Park",
        "city": "Pelham",
        "state": "AL",
        "comment": "north gate",
    }
    assert post(client, payload(location=loc)).status_code == 201
    report = SpotterReport.objects.get()
    report.geocode_status = "not_found"
    report.save()
    text, blocks = msg.spotter_report_message(report)
    flat = json.dumps(blocks, ensure_ascii=False)
    assert "Oak Mountain State Park, Pelham AL — not on the map" in flat
    assert "north gate" in flat
    assert feed.spotter_item(report)["lat"] is None
    data = client.get("/map/data/").json()
    assert data["reports"]["features"] == []  # listed, but not drawn
    assert "Oak Mountain" in client.get("/reports/recent/").content.decode()


# --- profile time zone -----------------------------------------------------------------------


def test_profile_time_zone_shows_on_report_page(client, spotter):  # noqa: F811
    spotter.time_zone = "America/New_York"
    spotter.save()
    client.force_login(spotter)
    body = client.get("/report/").content.decode()
    assert "Eastern Time (America/New_York)" in body
    profile = client.get("/accounts/profile/").content.decode()
    assert "Site default: Central Time (America/Chicago)" in profile


# --- migration of older reports -----------------------------------------------------------------


def test_old_reports_get_an_observation(spotter):  # noqa: F811
    report = SpotterReport.objects.create(
        hazard=HazardType.objects.get(code="hail"),
        magnitude=Decimal("1.00"),
        location=Point(-86.8, 33.5, srid=4326),
        location_source="device",
        observed_at=timezone.now(),
        submitted_by=spotter,
        moderation_status="published",
    )
    module = import_module("apps.reports.migrations.0006_structured_reports_data")
    module.forward(django_apps, None)
    obs = Observation.objects.get(report=report)
    assert (obs.kind, obs.value, obs.method) == ("hail", Decimal("1.00"), "measured")
    report.refresh_from_db()
    assert report.location_mode == "device"


def test_my_reports_show_local_time(client, spotter):  # noqa: F811
    SpotterReport.objects.create(
        hazard=HazardType.objects.get(code="hail"),
        location=Point(-86.8, 33.5, srid=4326),
        location_source="device",
        location_mode="device",
        observed_at=datetime(2026, 12, 1, 3, 2, tzinfo=UTC),
        observed_tz="America/Chicago",
        submitted_by=spotter,
        moderation_status="published",
    )
    client.force_login(spotter)
    page = client.get("/reports/mine/").content.decode()
    assert "2026-11-30 21:02 CST" in page  # 24-hour clock (ICS, FR-48)


def test_times_use_the_24_hour_clock():
    """ICS common terminology (FR-48): operational times on the 24-hour clock."""
    from types import SimpleNamespace

    report = SimpleNamespace(
        observed_at=datetime(2026, 12, 1, 1, 34, tzinfo=UTC), observed_tz="America/Chicago"
    )
    text = msg._observed(report)  # UTC and the site's local time (Central by default)
    assert text == "01:34Z Dec 01 (19:34 CST Nov 30)"
    report.observed_tz = "America/New_York"  # a reporter in another zone: also theirs
    assert msg._observed(report).endswith(" · entered 20:34 EST")
