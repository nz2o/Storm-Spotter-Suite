"""Alert links: IEM text product, NWS hazard page, and how they appear in Slack posts."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Point

from apps.alerts.links import iem_cow_url, iem_product_url, nws_hazards_url
from apps.alerts.nws import NWSClient
from apps.slack import blocks
from apps.slack.decide import Action


@pytest.fixture(autouse=True)
def classic_layout(monkeypatch):
    """These check the link row of the Classic layout (the card's: test_slack_cards)."""
    from apps.slack import cards

    monkeypatch.setattr(cards, "get", lambda: {**cards.DEFAULTS, "layout": "classic"})


def version(wmo, awips, sent, vtec=()):
    return SimpleNamespace(
        raw={"properties": {"parameters": {"WMOidentifier": [wmo], "AWIPSidentifier": [awips]}}},
        sent_at=sent,
        vtec=list(vtec),
        cap_id="urn:oid:x",
        headline="",
        severity="",
        urgency="",
    )


def test_iem_product_url_for_non_vtec_sps():
    # The live BMX SPS seen on dev: sent 16:33 CST = 22:33Z.
    v = version("WWUS84 KBMX 292233", "SPSBMX", datetime(2026, 11, 29, 22, 33, tzinfo=UTC))
    assert iem_product_url(v) == (
        "https://mesonet.agron.iastate.edu/p.php?pid=202611292233-KBMX-WWUS84-SPSBMX"
    )


def test_iem_product_url_across_midnight_and_month_end():
    v = version("WWUS84 KBMX 302359", "SPSBMX", datetime(2026, 12, 1, 0, 1, tzinfo=UTC))
    assert "pid=202611302359-" in iem_product_url(v)


def test_iem_product_url_missing_ids():
    assert iem_product_url(version("", "", datetime(2026, 1, 1, tzinfo=UTC))) is None


@pytest.mark.django_db
@pytest.mark.live_links
def test_nws_hazards_url_uses_points_and_caches():
    area = MultiPolygon(Point(-85.8, 33.6, srid=4326).buffer(0.05), srid=4326)
    points = {
        "properties": {
            "forecastZone": "https://api.weather.gov/zones/forecast/ALZ019",
            "county": "https://api.weather.gov/zones/county/ALC015",
            "relativeLocation": {"properties": {"city": "Oxford"}},
        }
    }
    with respx.mock(base_url="https://api.weather.gov") as mock:
        route = mock.get(url__regex=r"/points/").respond(200, json=points)
        url = nws_hazards_url(area, NWSClient())
        assert nws_hazards_url(area, NWSClient()) == url
    assert url == (
        "https://forecast.weather.gov/showsigwx.php?warnzone=ALZ019&warncounty=ALC015"
        "&local_place1=Oxford"
    )
    assert route.call_count == 1  # second lookup served from cache


@pytest.mark.django_db
@pytest.mark.live_links
def test_nws_hazards_url_none_outside_coverage():
    area = MultiPolygon(Point(-150, 20, srid=4326).buffer(0.05), srid=4326)
    with respx.mock(base_url="https://api.weather.gov") as mock:
        mock.get(url__regex=r"/points/").respond(404, json={"title": "Not Found"})
        assert nws_hazards_url(area, NWSClient()) is None


def _alert(vtec_year=None):
    return SimpleNamespace(
        event_type=SimpleNamespace(name="Special Weather Statement", emoji="🌦️ℹ️"),
        area_desc="Calhoun; Cleburne",
        office_id="BMX",
        ends_at=None,
        expires_at=None,
        vtec_year=vtec_year,
    )


def _links_text(message_blocks):
    return message_blocks[-1]["elements"][0]["text"]


def test_sps_post_gets_nws_and_iem_product_links_but_no_event_page():
    v = version("WWUS84 KBMX 292233", "SPSBMX", datetime(2026, 11, 29, 22, 33, tzinfo=UTC))
    _, message = blocks.alert_message(
        _alert(), v, Action.NEW, nws_url="https://forecast.weather.gov/showsigwx.php?x=1"
    )
    text = _links_text(message)
    assert "NWS hazard page" in text and "IEM product text" in text
    assert "IEM event page" not in text


def test_vtec_post_gets_all_three_links():
    v = version(
        "WWUS74 KJAN 292051",
        "NPWJAN",
        datetime(2026, 11, 29, 20, 51, tzinfo=UTC),
        vtec=["/O.CON.KJAN.WI.Y.0003.000000T0000Z-261130T0000Z/"],
    )
    _, message = blocks.alert_message(
        _alert(vtec_year=2026), v, Action.NEW, nws_url="https://forecast.weather.gov/x"
    )
    text = _links_text(message)
    assert all(label in text for label in ("NWS hazard page", "IEM product text", "IEM event page"))


def test_vtec_advisory_gets_no_cow_link():
    v = version(
        "WWUS74 KJAN 292051",
        "NPWJAN",
        datetime(2026, 11, 29, 20, 51, tzinfo=UTC),
        vtec=["/O.CON.KJAN.WI.Y.0003.000000T0000Z-261130T0000Z/"],
    )
    _, message = blocks.alert_message(_alert(vtec_year=2026), v, Action.NEW)
    assert "IEM Cow" not in _links_text(message)


def test_storm_based_warning_gets_the_cow_link():
    v = version(
        "WFUS54 KBMX 292251",
        "TORBMX",
        datetime(2026, 11, 29, 22, 51, tzinfo=UTC),
        vtec=["/O.NEW.KBMX.TO.W.0042.261129T2251Z-261129T2330Z/"],
    )
    _, message = blocks.alert_message(_alert(vtec_year=2026), v, Action.NEW)
    text = _links_text(message)
    url = (
        "https://mesonet.agron.iastate.edu/cow/?wfo=BMX&syear=2026&smonth=11&sday=29&shour=22"
        "&eyear=2026&emonth=11&eday=30&ehour=0"
    )
    assert f"<{url}|IEM Cow verification>" in text


def test_cow_url_fills_open_times_and_crosses_midnight():
    from apps.alerts import vtec

    primary = vtec.parse("/O.CON.KBMX.SV.W.0101.000000T0000Z-000000T0000Z/")
    issued = datetime(2026, 12, 31, 23, 40, tzinfo=UTC)
    url = iem_cow_url(primary, issued, None)
    assert "syear=2026&smonth=12&sday=31&shour=23&eyear=2027&emonth=1&eday=1&ehour=0" in url
    assert (
        iem_cow_url(vtec.parse("/O.NEW.KBMX.TO.A.0101.000000T0000Z-000000T0000Z/"), issued, None)
        is None
    )
    assert iem_cow_url(None, issued, None) is None
