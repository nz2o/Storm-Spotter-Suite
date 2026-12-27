"""NOAA Weather Radio coverage by county on the map (FR-54)."""

from decimal import Decimal
from pathlib import Path

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon

from apps.alerts import conditions, nwr
from apps.alerts.models import NwrCoverage, NwrTransmitter, Office, Zone
from apps.alerts.nws import WeatherGovFileClient
from apps.core import polling, status

pytestmark = pytest.mark.django_db
CCL = (Path(__file__).parent / "fixtures" / "nwr" / "ccl_al.js").read_text()
URL = "https://www.weather.gov/source/nwr/JS/CCL.js"


@pytest.fixture(autouse=True)
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(conditions, "start_fetch", calls.append)
    return calls


@pytest.fixture
def bmx():
    def box(x, y):
        return MultiPolygon(Polygon.from_bbox((x, y, x + 0.4, y + 0.4)), srid=4326)

    office = Office.objects.create(
        code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True, is_primary=True,
        boundary=box(-87, 33),
    )  # fmt: skip
    for ugc, name, x in (("ALC073", "Jefferson", -87.0), ("ALC117", "Shelby", -86.6),
                         ("ALC999", "Nowhere", -86.2)):  # fmt: skip
        Zone.objects.create(ugc=ugc, name=name, zone_type="county", state="AL", cwa="BMX",
                            geom=box(x, 33.2))  # fmt: skip
    return office


def web():
    return WeatherGovFileClient(user_agent="storm-spotter-suite tests")


def test_parse_the_listing():
    transmitters, coverage = nwr.parse(CCL)
    assert len(transmitters) == 32 and len(coverage) == 162
    kih54 = transmitters["KIH54"]
    assert kih54["frequency_mhz"] == Decimal("162.550") and kih54["power_watts"] == 1020
    assert kih54["office"] == "Birmingham, AL" and kih54["status"] == "normal"
    assert kih54["location"].y == pytest.approx(33.489, abs=0.01)
    jefferson = {c["callsign"] for c in coverage if c["county"] == "ALC073"}
    assert jefferson == {"KIH58", "KIH54", "WNG606", "KIH60"}


@pytest.mark.parametrize(
    ("same", "remarks", "part"),
    [("001073", "", ""), ("001073", "ALL", ""), ("101073", "", "Northwest"),
     ("001073", "C|E", "C, E"), ("301073", "E 1/2", "Northeast (E 1/2)")],
)  # fmt: skip
def test_which_part_of_the_county(same, remarks, part):
    assert nwr._part(same, remarks) == part


def test_partial_and_status_rows():
    text = (
        'ST[0] = "AL";\nCOUNTY[0] = "Shelby";\nSAME[0] = "201117";\nSITENAME[0] = "Demo";\n'
        'FREQ[0] = "162.4";\nCALLSIGN[0] = "WXA00";\nLAT[0] = "33";\nLON[0] = "-86.7";\n'
        'PWR[0] = "";\nSTATUS[0] = "OUT OF SERVICE";\nWFO[0] = "Birmingham|AL";\n'
        'REMARKS[0] = "";\n'
        'ST[1] = "AL";\nSAME[1] = "bogus";\nCALLSIGN[1] = "WXA01";\nFREQ[1] = "162.4";\n'
    )
    transmitters, coverage = nwr.parse(text)
    assert list(transmitters) == ["WXA00"]  # the row with no usable SAME code is skipped
    t = transmitters["WXA00"]
    assert t["status"] == "out_of_service" and t["power_watts"] is None
    assert t["frequency_mhz"] == Decimal("162.400")
    assert coverage == [{"callsign": "WXA00", "county": "ALC117", "same_code": "201117",
                         "county_name": "Shelby", "part": "North"}]  # fmt: skip


def test_coverage_levels():
    assert nwr.level([("normal", ""), ("out_of_service", "")]) == "full"
    assert nwr.level([("normal", "North"), ("degraded", "")]) == "partial"
    assert nwr.level([("degraded", ""), ("out_of_service", "")]) == "degraded"
    assert nwr.level([("out_of_service", "")]) == "out"
    assert nwr.level([]) == "none"


def test_ingest_and_a_failure_keeps_the_last_copy(bmx):
    conditions.mark_wanted("nwr")
    with respx.mock() as mock:
        mock.get(URL).respond(200, text=CCL, headers={"Content-Type": "text/javascript"})
        assert nwr.ingest(web()) == 32
    assert NwrTransmitter.objects.count() == 32 and NwrCoverage.objects.count() == 162
    assert "32 transmitters, 162 county listings" in status.feeds()["nwr"]["detail"]
    with respx.mock() as mock:
        mock.get(URL).respond(200, text="// nothing here")
        assert nwr.ingest(web()) == 0
    assert NwrTransmitter.objects.count() == 32  # kept
    assert not status.feeds()["nwr"]["ok"]


def test_not_fetched_until_someone_has_the_layer_on(client, bmx, started):
    with respx.mock() as nothing:
        assert nwr.ingest(web()) == 0
        assert not nothing.calls
    assert status.feeds()["nwr"]["detail"] == "Idle: no one has the layer on"
    data = client.get("/map/nwr/").json()
    assert data["pending"] is True and started == ["nwr"]
    assert data["counties"]["features"] == []  # nothing fetched yet: no grey counties


def test_map_layer(client, bmx):
    conditions.mark_wanted("nwr")
    with respx.mock() as mock:
        mock.get(URL).respond(200, text=CCL)
        nwr.ingest(web())
    NwrTransmitter.objects.filter(callsign="KIH54").update(status="out_of_service")
    NwrCoverage.objects.filter(county="ALC117", transmitter="KIH58").update(part="North")
    data = client.get("/map/nwr/").json()
    counties = {f["properties"]["ugc"]: f["properties"] for f in data["counties"]["features"]}
    assert counties["ALC073"]["level"] == "full" and counties["ALC073"]["same"] == "001073"
    shelby = counties["ALC117"]
    assert shelby["level"] == "partial" and shelby["label"] == "Partly covered"
    first = shelby["transmitters"][0]
    assert (first["callsign"], first["part"], first["freq"]) == ("KIH58", "North", "162.475")
    assert shelby["transmitters"][-1]["statusLabel"] == "Out of service"
    assert counties["ALC999"]["level"] == "none" and counties["ALC999"]["transmitters"] == []
    sites = {t["callsign"]: t for t in data["transmitters"]}
    assert sites["KIH54"]["color"] == "#ef4444"
    assert "Jefferson, AL" in sites["KIH54"]["counties"]
    assert set(sites) == {"KIH58", "KIH54", "WNG606", "KIH60"}  # only those serving the area
    assert [lv["key"] for lv in data["levels"]][0] == "full"


def test_on_the_map_and_in_polling(client, bmx):
    assert '"nwrUrl": "/map/nwr/"' in client.get("/").content.decode()
    assert polling.FEEDS_BY_KEY["nwr"].default == 86400
    assert "nwr" in conditions.FEED_TASKS


def test_an_unchanged_listing_isnt_downloaded_again(bmx):
    conditions.mark_wanted("nwr")
    with respx.mock() as mock:
        route = mock.get(URL)
        route.side_effect = lambda request: (
            respx.MockResponse(304)
            if request.headers.get("if-none-match") == '"v1"'
            else respx.MockResponse(200, text=CCL, headers={"ETag": '"v1"'})
        )
        assert nwr.ingest(web()) == 32
        assert nwr.ingest(web()) == 0
        assert route.calls[1].request.headers["if-none-match"] == '"v1"'
    assert NwrTransmitter.objects.count() == 32  # the stored copy stands
    assert status.feeds()["nwr"]["ok"] and "Unchanged" in status.feeds()["nwr"]["detail"]


def test_with_nothing_stored_the_listing_is_fetched_whole(bmx):
    conditions.mark_wanted("nwr")
    with respx.mock() as mock:
        mock.get(URL).respond(200, text=CCL, headers={"ETag": '"v1"'})
        nwr.ingest(web())
    NwrCoverage.objects.all().delete()
    NwrTransmitter.objects.all().delete()
    with respx.mock() as mock:
        route = mock.get(URL).respond(200, text=CCL, headers={"ETag": '"v1"'})
        assert nwr.ingest(web()) == 32
        assert "if-none-match" not in route.calls[0].request.headers
