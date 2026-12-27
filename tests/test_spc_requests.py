"""SPC asked as little as possible (owner request 2026-12-26): IEM first, SPC's outlook
files on SPC's schedule, MDs pushed by NWWS-OI with the poll as a backstop."""

from datetime import UTC, datetime, timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon

from apps.alerts import spc, spc_source, tasks
from apps.alerts.models import SpcProduct
from apps.alerts.nws import SpcClient
from apps.alerts.nwws import normalize
from apps.core import status
from tests.conftest import FIXTURES

pytestmark = pytest.mark.django_db

SPC = "https://www.spc.noaa.gov"
CONUS = MultiPolygon(Polygon.from_bbox((-125, 24, -66, 50)), srid=4326)
PANHANDLE = MultiPolygon(Polygon.from_bbox((-87, 29.5, -83.5, 32)), srid=4326)


def test_iem_is_tried_first_by_default():
    assert spc_source.order() == ["iem", "spc"]


def test_issuance_windows_follow_spcs_schedule():
    at = lambda h, m: datetime(2026, 12, 26, h, m, tzinfo=UTC)  # noqa: E731
    assert spc_source.in_issuance_window("D1", at(12, 50))
    assert spc_source.in_issuance_window("D1", at(13, 40))
    assert not spc_source.in_issuance_window("D1", at(11, 0))
    assert spc_source.in_issuance_window("D1", at(1, 20))  # the 01Z update
    assert not spc_source.in_issuance_window("D2", at(12, 0))


def test_spc_outlooks_are_checked_hourly_between_issuances():
    quiet = datetime(2026, 12, 26, 11, 0, tzinfo=UTC)
    assert not spc_source.in_issuance_window("D1", quiet)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"{SPC}/products/outlook/day1otlk_cat.lyr.geojson").respond(304)
        for minutes in (0, 2, 4):
            spc.ingest_outlooks(SpcClient(), {"BMX": CONUS}, kinds=["D1"],
                                now=quiet + timedelta(minutes=minutes))  # fmt: skip
    assert route.call_count == 1


def test_spc_outlooks_are_checked_every_poll_around_an_issuance():
    due = datetime(2026, 12, 26, 13, 5, tzinfo=UTC)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"{SPC}/products/outlook/day1otlk_cat.lyr.geojson").respond(304)
        for minutes in (0, 2, 4):
            spc.ingest_outlooks(SpcClient(), {"BMX": CONUS}, kinds=["D1"],
                                now=due + timedelta(minutes=minutes))  # fmt: skip
    assert route.call_count == 3


def _nwws(ok=True, detail="Connected to NWWS-OI; products arriving (last 3s ago)", age=10):
    status.set_feed("nwws", ok, detail, now=datetime.now(UTC) - timedelta(seconds=age))


def test_md_poll_runs_every_time_without_nwws():
    assert spc_source.md_poll_due() and spc_source.md_poll_due()
    _nwws(ok=False, detail="NWWS-OI login rejected")
    assert spc_source.md_poll_due() and spc_source.md_poll_due()
    _nwws(age=600)  # a stale "connected": the nwws service has stopped
    assert spc_source.md_poll_due() and spc_source.md_poll_due()


def test_md_poll_is_only_a_backstop_while_nwws_pushes():
    _nwws()
    assert spc_source.md_poll_due()
    assert not spc_source.md_poll_due()


def test_the_md_task_skips_spc_while_nwws_pushes(monkeypatch):
    _nwws()
    spc_source.md_poll_due()  # this backstop window's poll has run
    monkeypatch.setattr(tasks, "_spc_setup", lambda feed: pytest.fail("polled SPC"))
    assert tasks.ingest_spc_mds() == 0


def _nwws_text():
    # As NWWS-OI sends it: CR CR LF line ends.
    return (FIXTURES / "iem" / "nwstext_md2586.txt").read_text().replace("\n", "\r\r\n")


def test_an_md_pushed_by_nwws_is_stored_once():
    pid = spc.store_md_text(normalize(_nwws_text()), {"TAE": PANHANDLE})
    product = SpcProduct.objects.get(pk=pid)
    assert product.md_number == 2586 and product.overlap_offices == ["TAE"]
    assert product.source_url == f"{SPC}/products/md/md2586.html"
    assert spc.store_md_text(normalize(_nwws_text()), {"TAE": PANHANDLE}) is None
    assert SpcProduct.objects.filter(md_number=2586).count() == 1


def test_text_that_isnt_an_md_is_ignored():
    assert spc.store_md_text("000\nACUS11 KWNS 231851\nSWOMCD\n", {"TAE": PANHANDLE}) is None
