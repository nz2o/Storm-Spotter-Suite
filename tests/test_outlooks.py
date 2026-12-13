"""Hazardous Weather Outlooks and Area Hydrologic Discussions on the map and home page
(FR-121, FR-122)."""

from datetime import timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.alerts import outlooks, tasks
from apps.alerts.models import GraphicalOutlook, Office, TextProduct
from apps.alerts.nws import NWSClient
from apps.core import status
from apps.slack.models import RelayStream
from tests.conftest import load_fixture

pytestmark = pytest.mark.django_db
API = "https://api.weather.gov"
HWO = load_fixture("nws/hwo_tsa_sample.json")
AHD = load_fixture("nws/ahd_nwc_sample.json")
GHWO = load_fixture("nws/ghwo_bmx_chicklet.json")
LEGEND = load_fixture("nws/ghwo_bmx_legend.json")


def square(lon, lat):
    return MultiPolygon(Polygon.from_bbox((lon - 0.5, lat - 0.5, lon + 0.5, lat + 0.5)), srid=4326)


@pytest.fixture
def offices():
    Office.objects.create(
        code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True, is_primary=True,
        boundary=square(-86.8, 33.3),
    )  # fmt: skip
    Office.objects.create(
        code="JAN", name="NWS Jackson", states=["MS"], is_selected=True,
        boundary=square(-90.2, 32.3),
    )  # fmt: skip


def product(kind, text, hours_ago, office=None, attn=()):
    return TextProduct.objects.create(
        product_id=f"{kind}-{hours_ago}-{office}",
        product_type=kind,
        office_id=office,
        attn_offices=list(attn),
        issued_at=timezone.now() - timedelta(hours=hours_ago),
        product_text=text,
        received_at=timezone.now(),
    )


def test_reading_an_hwo():
    s = outlooks.hwo_summary(HWO["productText"])
    assert s["headline"] == "Winter Weather Forecast Sunday Night And Monday"
    assert s["day_one"] == "No hazardous weather is expected at this time."
    assert s["spotter"] == "Spotter Activation Not Expected."
    assert s["days_two_seven"].startswith("SUNDAY AND MONDAY...Winter Weather Potential")
    assert outlooks.hwo_summary("nothing useful") == {
        "headline": "", "day_one": "", "spotter": "", "days_two_seven": ""
    }  # fmt: skip


def test_reading_an_ahd():
    text = AHD["productText"]
    assert outlooks.attn_offices(text) == ["BMX", "HUN", "OHX", "GSP", "RNK", "MRX", "FFC"]
    assert outlooks.ahd_summary(text) == {
        "number": 286,
        "impacts": "Isolated flash, urban, and small stream flooding possible",
        "where": "Northern Alabama into Southern Appalachians",
        "when": "Through this afternoon",
    }


def test_ahd_ingest_stores_national_products_with_their_offices():
    issued = parse_datetime(AHD["issuanceTime"])
    listing = {"@graph": [{"id": AHD["id"], "issuanceTime": AHD["issuanceTime"]},
                          {"id": "old", "issuanceTime": "2026-11-01T00:00:00+00:00"}]}  # fmt: skip
    with respx.mock(base_url=API) as mock:
        mock.get(API + "/products/types/AHD/locations/NWC").respond(200, json=listing)
        mock.get(f"/products/{AHD['id']}").respond(200, json=AHD)
        (new,) = outlooks.ingest_ahd(NWSClient(), now=issued + timedelta(hours=1))
        stored = TextProduct.objects.get(id=new)
        assert stored.office is None and "BMX" in stored.attn_offices
        assert outlooks.ingest_ahd(NWSClient(), now=issued + timedelta(hours=1)) == []
    assert status.feeds()["ahd:NWC"]["ok"]


def test_an_office_product_must_have_an_office():
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        product("HWO", "x", 1)


def test_task_fetches_hwo_and_ahd_for_the_map_but_relays_only_ticked_types(offices, monkeypatch):
    from apps.slack import tasks as slack_tasks

    relayed = []
    monkeypatch.setattr(slack_tasks.relay_text_product, "delay", relayed.append)
    RelayStream.objects.filter(code="alerts").update(product_types=[])
    now = timezone.now().isoformat()
    with respx.mock(assert_all_called=False) as web:
        web.get(url__regex=r"https://www\.weather\.gov/source/bmx/ghwo/chicklet\.json").respond(
            200, json=GHWO
        )
        web.get(url__regex=r"https://www\.weather\.gov/source/bmx/ghwo/legend\.json").respond(
            200, json=LEGEND
        )
        web.get(url__regex=r"https://www\.weather\.gov/source/jan/").respond(404)
        mock = web
        mock.get(API + "/products/types/HWO/locations/BMX").respond(
            200, json={"@graph": [{"id": "h1", "issuanceTime": now}]}
        )
        mock.get(API + "/products/types/HWO/locations/JAN").respond(200, json={"@graph": []})
        mock.get(API + "/products/h1").respond(200, json={**HWO, "id": "h1", "issuanceTime": now})
        mock.get(API + "/products/types/AHD/locations/NWC").respond(
            200, json={"@graph": [{"id": "a1", "issuanceTime": now}]}
        )
        mock.get(API + "/products/a1").respond(200, json={**AHD, "id": "a1", "issuanceTime": now})
        assert tasks.ingest_text_products() == 2
    assert relayed == []  # HWO not ticked for Slack
    assert set(TextProduct.objects.values_list("product_type", flat=True)) == {"HWO", "AHD"}
    assert GraphicalOutlook.objects.filter(office_id="BMX").exists()
    feeds = status.feeds()
    assert feeds["ghwo:JAN"]["ok"] and "no graphical outlook" in feeds["ghwo:JAN"]["detail"]


def test_current_keeps_fresh_ones_for_the_offices_they_name(offices):
    hwo = product("HWO", HWO["productText"], 2, office="BMX")
    product("HWO", HWO["productText"], 40, office="JAN")  # too old
    ahd = product("AHD", AHD["productText"], 3, attn=["BMX", "HUN"])
    product("AHD", AHD["productText"], 13, attn=["BMX"])  # too old
    product("AHD", AHD["productText"], 1, attn=["OUN"])  # not ours
    rows = {r["office"].code: r for r in outlooks.current()}
    assert list(rows) == ["BMX", "JAN"]  # primary first
    assert rows["BMX"]["hwo"] == hwo and [a for a, _ in rows["BMX"]["ahds"]] == [ahd]
    assert rows["JAN"]["hwo"] is None and rows["JAN"]["ahds"] == []


def test_map_layer_panel_and_detail(client, offices):
    hwo = product("HWO", HWO["productText"], 2, office="BMX")
    ahd = product("AHD", AHD["productText"], 3, attn=["BMX"])
    data = client.get("/map/outlooks/").json()["offices"]
    assert [o["office"] for o in data] == ["BMX"]  # JAN has nothing to show
    bmx = data[0]
    assert bmx["hwo"]["spotter"] == "Spotter Activation Not Expected."
    assert bmx["url"] == "/outlooks/office/BMX/" and bmx["ghwo"] is None
    assert bmx["ahds"][0]["number"] == 286 and bmx["ahds"][0]["url"] == f"/outlooks/{ahd.pk}/"
    assert -87.3 < bmx["lon"] < -86.3 and 32.8 < bmx["lat"] < 33.8  # inside its area
    panel = client.get("/outlooks/").content.decode()
    assert "Spotter Activation Not Expected." in panel and "AHD #286" in panel
    assert "No Hazardous Weather Outlook in the last day or two" in panel  # JAN
    page = client.get(f"/outlooks/{ahd.pk}/").content.decode()
    assert "Area Hydrologic Discussion #286" in page and "BMX" in page and "<pre" in page
    page = client.get("/outlooks/office/BMX/").content.decode()
    assert "Text outlook" in page and "Spotter Activation Not Expected." in page
    assert client.get("/outlooks/office/OUN/").status_code == 404  # not a selected office
    page = client.get(f"/outlooks/{hwo.pk}/").content.decode()
    assert "Hazardous Weather Outlook · NWS Birmingham" in page
    ftm = product("FTM", "radar down", 1, office="BMX")
    assert client.get(f"/outlooks/{ftm.pk}/").status_code == 404


def test_home_page_and_map_config(client, offices):
    page = client.get("/").content.decode()
    assert 'hx-get="/outlooks/"' in page and '"outlooksUrl": "/map/outlooks/"' in page


def stored_ghwo(office="BMX", hours_ago=1):
    generated, hazards = outlooks.parse_ghwo(GHWO, LEGEND, "https://www.weather.gov")
    return GraphicalOutlook.objects.create(
        office_id=office,
        generated_at=timezone.now() - timedelta(hours=hours_ago),
        hazards=hazards,
        legend=LEGEND,
        fetched_at=timezone.now(),
    )


def test_reading_a_graphical_outlook():
    generated, hazards = outlooks.parse_ghwo(GHWO, LEGEND, "https://www.weather.gov")
    assert generated == parse_datetime("2026-12-13T00:46:19Z")
    names = [h["name"] for h in hazards]
    assert names[0] == "Severe Thunderstorm Risk" and "Winter Storm Risk" in names
    lightning = next(h for h in hazards if h["name"] == "Lightning Risk")["days"]
    assert [d["label"] for d in lightning[:3]] == ["Tonight", "Sun", "Mon"]  # issued 6 PM
    assert lightning[0]["level"] == 0 and lightning[1]["level"] == 1
    assert lightning[1]["definition"].startswith("Isolated thunderstorms")
    assert lightning[1]["image"].startswith("https://www.weather.gov/images/bmx/ghwo/")
    summary = outlooks.ghwo_summary(GraphicalOutlook(hazards=hazards))
    assert summary["top"] == 1 and summary["color"] == "#f4f257"
    assert [n[:3] for n in summary["notable"]] == [
        ("Sun", "Lightning", 1),
        ("Mon", "Extreme Cold", 1),
    ]


def test_ghwo_ingest_keeps_the_last_copy_when_unchanged(offices):
    from apps.alerts.nws import WeatherGovClient

    with respx.mock(base_url="https://www.weather.gov") as web:
        chick = web.get("/source/bmx/ghwo/chicklet.json")
        chick.respond(200, json=GHWO, headers={"etag": '"v1"'})
        web.get("/source/bmx/ghwo/legend.json").respond(200, json=LEGEND)
        web.get("/source/jan/ghwo/chicklet.json").respond(500)
        assert outlooks.ingest_ghwo(WeatherGovClient(sleep=lambda s: None)) == 1
        assert not status.feeds()["ghwo:JAN"]["ok"]  # a real failure is shown as one
        chick.respond(304)
        assert outlooks.ingest_ghwo(WeatherGovClient(sleep=lambda s: None)) == 0
    stored = GraphicalOutlook.objects.get(office_id="BMX")
    assert stored.hazards and status.feeds()["ghwo:BMX"]["detail"] == "Unchanged (ETag)"


def test_graphical_outlook_in_panel_map_and_popup(client, offices):
    stored_ghwo()
    stored_ghwo("JAN", hours_ago=60)  # too old to show
    panel = client.get("/outlooks/").content.decode()
    assert "Sun: Lightning 1 · Mon: Extreme Cold 1" in panel
    assert "No Hazardous Weather Outlook in the last day or two" in panel  # JAN
    (bmx,) = client.get("/map/outlooks/").json()["offices"]
    assert bmx["hwo"] is None and bmx["ghwo"]["top"] == 1
    assert bmx["ghwo"]["notable"][0] == {
        "label": "Sun", "hazard": "Lightning", "level": 1,
        "definition": bmx["ghwo"]["notable"][0]["definition"],
    }  # fmt: skip
    assert bmx["url"] == "/outlooks/office/BMX/"
    page = client.get("/outlooks/office/BMX/").content.decode()
    assert 'class="ghwo-table"' in page and "Extreme Cold" in page
    assert "https://www.weather.gov/images/bmx/ghwo/" in page  # the risk maps
    assert "https://www.weather.gov/ghwo?wfo=bmx" in page and "Text outlook" not in page
