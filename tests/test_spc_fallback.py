"""SPC refusing this server (HTTP 403 back-off) and IEM as the fallback source."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.cache import cache
from django.urls import reverse

from apps.alerts import spc, spc_source
from apps.alerts.models import SpcProduct
from apps.alerts.nws import IemSpcClient, NWSBlocked, SpcClient
from apps.core import status, upstream
from tests.conftest import FIXTURES

pytestmark = pytest.mark.django_db

SPC = "https://www.spc.noaa.gov"
IEM = "https://mesonet.agron.iastate.edu"
SPC_HOST = "www.spc.noaa.gov"
# Most of the lower 48: overlaps any outlook area.
CONUS = MultiPolygon(Polygon.from_bbox((-125, 24, -66, 50)), srid=4326)
PANHANDLE = MultiPolygon(Polygon.from_bbox((-87, 29.5, -83.5, 32)), srid=4326)
BLOCK_PAGE = (
    '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">'
    "<HTML><HEAD><TITLE>ERROR: The request could not be satisfied</TITLE></HEAD></HTML>"
)


def iem_outlook():
    return json.loads((FIXTURES / "iem" / "spc_outlook_day1_20261223_c13.geojson").read_text())


def iem_mcds():
    return json.loads((FIXTURES / "iem" / "spc_mcd_2586.geojson").read_text())


def iem_md_text():
    return (FIXTURES / "iem" / "nwstext_md2586.txt").read_text()


@pytest.fixture(autouse=True)
def spc_on_schedule(monkeypatch):
    """SPC's outlook files are asked every poll here (the schedule is in test_spc_requests)."""
    monkeypatch.setattr(spc_source, "spc_outlook_due", lambda kind, now: True)


@pytest.fixture(autouse=True)
def clean_redis():
    client = upstream._redis()
    for pattern in ("sss:up:*", "sss:spc:iem:*", "sss:nws:etag:*"):
        for key in client.scan_iter(pattern):
            client.delete(key)
    cache.clear()
    yield


# --- the 403 back-off -----------------------------------------------------------------------


def test_a_403_pauses_the_host_longer_each_time_in_a_row():
    upstream.record(SPC_HOST, "blocked", detail="GET /x")
    assert 1790 <= upstream.cooldown_remaining(SPC_HOST) <= 1800
    assert upstream.pause_reason(SPC_HOST) == "blocked"
    assert "refusing this server's address" in str(status.events())

    upstream._redis().delete(f"sss:up:cool:{SPC_HOST}")  # the pause ends; blocked again
    upstream.record(SPC_HOST, "blocked")
    assert 3590 <= upstream.cooldown_remaining(SPC_HOST) <= 3600

    for _ in range(6):
        upstream._redis().delete(f"sss:up:cool:{SPC_HOST}")
        upstream.record(SPC_HOST, "blocked")
    assert upstream.cooldown_remaining(SPC_HOST) <= upstream.MAX_BLOCK_COOLDOWN


def test_a_successful_call_resets_the_count():
    upstream.record(SPC_HOST, "blocked")
    upstream._redis().delete(f"sss:up:cool:{SPC_HOST}")
    upstream.record(SPC_HOST, "ok")
    upstream.record(SPC_HOST, "blocked")
    assert upstream.cooldown_remaining(SPC_HOST) <= upstream.BLOCK_COOLDOWN


def test_client_gives_up_at_once_on_403_and_then_makes_no_calls():
    with respx.mock(base_url=SPC) as mock:
        route = mock.get("/products/spcmdrss.xml").respond(403, text=BLOCK_PAGE)
        with pytest.raises(NWSBlocked):
            SpcClient(sleep=lambda s: None).get_text("/products/spcmdrss.xml")
        assert route.call_count == 1  # not retried
        with pytest.raises(NWSBlocked, match="paused"):
            SpcClient(sleep=lambda s: None).get_text("/products/spcmdrss.xml")
        assert route.call_count == 1  # paused: no request at all
    row = next(r for r in upstream.snapshot() if r["host"] == SPC_HOST)
    assert row["counts"]["blocked"] == 1 and row["blocked"]


# --- the IEM schedule and layers --------------------------------------------------------------


def test_due_issuances_follow_spcs_schedule():
    at = datetime(2026, 12, 23, 14, 0, tzinfo=UTC)
    valid, cycle, _ = spc_source.due_issuances("D1", at)[0]
    assert (valid, cycle) == (date(2026, 12, 23), 13)
    late = datetime(2026, 12, 24, 1, 30, tzinfo=UTC)  # the 01Z update of yesterday's Day 1
    assert spc_source.due_issuances("D1", late)[0][:2] == (date(2026, 12, 23), 1)
    early = datetime(2026, 12, 23, 6, 2, tzinfo=UTC)  # 06Z not due yet (IEM needs a moment)
    assert spc_source.due_issuances("D1", early)[0][:2] == (date(2026, 12, 22), 1)
    valid, cycle, _ = spc_source.due_issuances("D2", at)[0]
    assert (valid, cycle) == (date(2026, 12, 24), 7)


def test_iem_outlook_becomes_spc_style_layers():
    layers = spc_source.to_layers("D1", {1: iem_outlook()})
    assert set(layers) == {"cat", "torn", "hail", "wind"}
    cats = {f["properties"]["LABEL"]: f["properties"] for f in layers["cat"]["features"]}
    assert set(cats) == {"TSTM", "MRGL", "SLGT"}
    assert (cats["SLGT"]["DN"], cats["SLGT"]["fill"], cats["SLGT"]["LABEL2"]) == (
        4, "#FFE066", "Slight Risk",
    )  # fmt: skip
    assert cats["SLGT"]["ISSUE_ISO"] == "2026-12-23T12:56:00Z"  # when it went out
    assert cats["SLGT"]["VALID_ISO"] == "2026-12-23T13:00:00Z"
    torn = {f["properties"]["LABEL"]: f["properties"] for f in layers["torn"]["features"]}
    assert torn["CIG1"]["fill"] == "#888888"  # hatched on the map
    assert torn["0.05"]["LABEL2"] == "5% Tornado Risk"
    # Read by the same code as SPC's own layers.
    offices, top, details = spc.summarize_outlook("D1", layers, {"BMX": CONUS})
    assert top == "SLGT" and details["probabilities"]["torn"]["intensity"] == 1


def test_an_issuance_with_no_areas_still_has_its_times():
    meta_only = {"features": [{"geometry": None, "properties": {
        "category": None, "threshold": None, "issue": "2026-12-22T17:00:00Z",
        "product_issue": "2026-12-22T16:32:00Z", "expire": "2026-12-23T12:00:00Z"}}]}  # fmt: skip
    layers = spc_source.to_layers("FW1", {1: meta_only})
    first = layers["windrh"]["features"][0]["properties"]
    assert first["DN"] == 0 and first["ISSUE_ISO"] == "2026-12-22T16:32:00Z"


# --- falling back -----------------------------------------------------------------------------


def serve_iem_day1(mock, features=True):
    route = mock.get(f"{IEM}/api/1/nws/spc_outlook.geojson")
    route.respond(200, json=iem_outlook() if features else {"features": []})
    return route


def test_outlook_comes_from_iem_when_spc_refuses(monkeypatch):
    now = datetime(2026, 12, 23, 14, 0, tzinfo=UTC)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__startswith=SPC).respond(403, text=BLOCK_PAGE)
        iem = serve_iem_day1(mock)
        new = spc.ingest_outlooks(
            SpcClient(sleep=lambda s: None), {"BMX": CONUS}, kinds=["D1"], now=now,
            sources=["spc", "iem"], iem=IemSpcClient(sleep=lambda s: None),
        )  # fmt: skip
        assert iem.calls.last.request.url.params["cycle"] == "13"
    (product,) = SpcProduct.objects.filter(pk__in=new)
    assert product.kind == "D1" and product.max_category == "SLGT"
    assert product.source_url == f"{SPC}/products/outlook/day1otlk.html"  # links stay SPC's
    feed = status.feeds()["spc:outlooks"]
    assert feed["ok"] and "from IEM for D1" in feed["detail"]


def test_iem_isnt_asked_again_for_an_issuance_already_stored():
    now = datetime(2026, 12, 23, 14, 0, tzinfo=UTC)
    kwargs = {"kinds": ["D1"], "sources": ["iem"], "iem": IemSpcClient(sleep=lambda s: None)}
    with respx.mock(assert_all_called=False) as mock:
        route = serve_iem_day1(mock)
        assert len(spc.ingest_outlooks(None, {"BMX": CONUS}, now=now, **kwargs)) == 1
        upstream._redis().delete("sss:spc:iem:outlooks")  # past the few-minute throttle
        later = now + timedelta(minutes=10)
        assert spc.ingest_outlooks(None, {"BMX": CONUS}, now=later, **kwargs) == []
        assert route.call_count == 1  # nothing new due: IEM wasn't asked


def test_iem_is_asked_for_outlooks_at_most_every_few_minutes():
    now = datetime(2026, 12, 23, 14, 0, tzinfo=UTC)
    kwargs = {"kinds": ["D1"], "sources": ["iem"], "iem": IemSpcClient(sleep=lambda s: None)}
    with respx.mock(assert_all_called=False) as mock:
        route = serve_iem_day1(mock, features=False)  # not on IEM yet
        spc.ingest_outlooks(None, {"BMX": CONUS}, now=now, **kwargs)
        calls = route.call_count
        spc.ingest_outlooks(None, {"BMX": CONUS}, now=now + timedelta(minutes=2), **kwargs)
        assert route.call_count == calls


def test_spc_unchanged_doesnt_fall_back():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__startswith=SPC).respond(304)
        iem = serve_iem_day1(mock)
        spc.ingest_outlooks(
            SpcClient(), {"BMX": CONUS}, kinds=["D1"], sources=["spc", "iem"],
            iem=IemSpcClient(),
        )  # fmt: skip
        assert not iem.called


def test_md_comes_from_iem_when_spc_refuses():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__startswith=SPC).respond(403, text=BLOCK_PAGE)
        mock.get(f"{IEM}/api/1/nws/spc_mcd.geojson").respond(200, json=iem_mcds())
        mock.get(f"{IEM}/api/1/nwstext/202612231851-KWNS-ACUS11-SWOMCD").respond(
            200, text=iem_md_text()
        )
        (pid,) = spc.ingest_mds(
            SpcClient(sleep=lambda s: None), {"TAE": PANHANDLE}, sources=["spc", "iem"],
            iem=IemSpcClient(sleep=lambda s: None),
        )  # fmt: skip
    product = SpcProduct.objects.get(pk=pid)
    assert product.md_number == 2586 and product.overlap_offices == ["TAE"]
    assert product.details["attn_wfos"] == ["TAE"]
    assert product.source_url == f"{SPC}/products/md/md2586.html"
    assert product.issued_at == datetime(2026, 12, 23, 18, 51, tzinfo=UTC)
    feed = status.feeds()["spc:md"]
    assert feed["ok"] and "from IEM" in feed["detail"]


def test_an_md_page_spc_refuses_is_read_from_iem():
    rss = "<rss><item><link>https://www.spc.noaa.gov/products/md/md2586.html</link></item></rss>"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{SPC}/products/spcmdrss.xml").respond(200, text=rss)
        mock.get(f"{SPC}/products/md/md2586.html").respond(500)
        mock.get(f"{IEM}/api/1/nws/spc_mcd.geojson").respond(200, json=iem_mcds())
        mock.get(f"{IEM}/api/1/nwstext/202612231851-KWNS-ACUS11-SWOMCD").respond(
            200, text=iem_md_text()
        )
        (pid,) = spc.ingest_mds(
            SpcClient(sleep=lambda s: None), {"TAE": PANHANDLE}, sources=["spc", "iem"],
            iem=IemSpcClient(sleep=lambda s: None),
        )  # fmt: skip
    assert SpcProduct.objects.get(pk=pid).md_number == 2586


def test_no_fallback_means_spcs_failure_is_reported():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__startswith=SPC).respond(403, text=BLOCK_PAGE)
        assert spc.ingest_mds(SpcClient(sleep=lambda s: None), {"TAE": PANHANDLE}) == []
    feed = status.feeds()["spc:md"]
    assert not feed["ok"] and "403" in feed["detail"]


# --- the setting ------------------------------------------------------------------------------


def test_config_defaults_and_order():
    assert spc_source.config() == {"primary": "iem", "fallback": "spc"}
    spc_source.save_config("iem", "iem")
    assert spc_source.config() == {"primary": "iem", "fallback": ""}
    assert spc_source.order() == ["iem"]
    assert spc_source.hosts() == ["mesonet.agron.iastate.edu"]


@pytest.mark.urls("spotter.urls_admin")
def test_polling_page_saves_the_sources(client, django_user_model):
    admin = django_user_model.objects.create_superuser("boss", "b@example.org", "x")
    client.force_login(admin)
    page = client.get(reverse("console:polling")).content.decode()
    assert "where they come from" in page
    response = client.post(reverse("console:spc-source"), {"primary": "spc", "fallback": "iem"})
    assert response.status_code == 302 and response["Location"].endswith("#spc-source")
    assert spc_source.config() == {"primary": "spc", "fallback": "iem"}
    client.post(reverse("console:spc-source"), {"primary": "nope", "fallback": ""})
    assert spc_source.config()["primary"] == "spc"


def test_tasks_pass_the_configured_sources():
    from apps.alerts import tasks

    assert tasks._spc_sources()["sources"] == ["iem", "spc"]
    assert isinstance(tasks._spc_sources()["iem"], IemSpcClient)
    spc_source.save_config("spc", "")
    assert tasks._spc_sources() == {"sources": ["spc"], "iem": None}
