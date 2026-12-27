"""Text products from NWWS-OI (owner request 2026-12-26), with the API polls as backstop."""

from datetime import UTC, datetime, timedelta

import pytest
import respx
from django.conf import settings

from apps.alerts import lsr, nwws_listener, nwws_text, outlooks, tasks
from apps.alerts.models import Office, TextProduct
from apps.alerts.nws import NWSClient
from apps.core import status
from tests.conftest import load_fixture

pytestmark = pytest.mark.django_db
API = settings.NWS_API_BASE


@pytest.fixture(autouse=True)
def same_connection(monkeypatch):
    """The listener's threads drop stale connections; here they'd drop the test's own."""
    monkeypatch.setattr(nwws_listener, "close_old_connections", lambda: None)


@pytest.fixture
def oun():
    return Office.objects.create(code="OUN", name="NWS Norman", states=["OK"], is_selected=True)


def _wire(name):
    """A fixture product as NWWS-OI sends it (CR CR LF line ends) and its stanza meta."""
    data = load_fixture(f"nws/{name}.json")
    issued = datetime.fromisoformat(data["issuanceTime"])
    meta = {"awipsid": data["productText"].split("\n")[3].strip(),
            "issue": issued.strftime("%Y-%m-%dT%H:%M:%SZ"), "id": f"{name}.1"}  # fmt: skip
    return data, data["productText"].replace("\n", "\r\r\n"), meta


def _nwws_up(age=10):
    status.set_feed("nwws", True, "Connected to NWWS-OI; products arriving (last 2s ago)",
                    now=datetime.now(UTC) - timedelta(seconds=age))  # fmt: skip


def test_which_products_are_taken():
    assert nwws_text.taken("LSROUN", {"OUN"}) and nwws_text.taken("HWOOUN", {"OUN"})
    assert nwws_text.taken("FTMOUN", {"OUN"}) and nwws_text.taken("PNSOUN", {"OUN"})
    assert nwws_text.taken("AHDNWC", set())
    assert not nwws_text.taken("LSRBMX", {"OUN"})  # not a selected CWA
    assert not nwws_text.taken("AFDOUN", {"OUN"})  # not a type the app uses


def test_a_pushed_lsr_is_stored_and_its_reports_relayed(oun, monkeypatch):
    from apps.slack import tasks as slack_tasks

    sent = []
    monkeypatch.setattr(slack_tasks.relay_storm_report, "delay",
                        lambda report_id, corrected=False: sent.append(report_id))  # fmt: skip
    _data, text, meta = _wire("lsr_OUN")
    outcome = nwws_listener._handle_text(text, meta)
    product = TextProduct.objects.get()
    assert product.product_id.startswith("nwws:") and product.office == oun
    assert product.issued_at == datetime(2026, 11, 29, 11, 11, tzinfo=UTC)
    assert sent and outcome == f"{len(sent)} storm report change(s)"
    assert nwws_text.store(text, meta) == (None, None)  # sent twice: stored once
    assert TextProduct.objects.count() == 1


def test_the_poll_doesnt_fetch_what_nwws_gave(oun):
    data, text, meta = _wire("lsr_OUN")
    nwws_text.store(text, meta)
    listing = {"@graph": [{"id": data["id"], "issuanceTime": data["issuanceTime"]}]}
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.get("/products/types/LSR/locations/OUN").respond(200, json=listing)
        product = mock.get(f"/products/{data['id']}").respond(200, json=data)
        lsr.ingest_lsr(NWSClient(user_agent="tests"), now=datetime(2026, 11, 29, 12, tzinfo=UTC))
    assert not product.called and TextProduct.objects.count() == 1


def test_nwws_skips_what_the_poll_already_stored(oun):
    data, text, meta = _wire("lsr_OUN")
    lsr._store_product(data, "LSR", oun, datetime(2026, 11, 29, 11, 12, tzinfo=UTC))
    assert nwws_text.store(text, meta) == (None, None)
    assert TextProduct.objects.count() == 1


def test_a_pushed_ftm_goes_to_slack_only_when_ticked(monkeypatch):
    from apps.slack import tasks as slack_tasks
    from apps.slack.models import RelayStream

    Office.objects.create(code="LWX", name="NWS Sterling", states=["VA"], is_selected=True)
    sent = []
    monkeypatch.setattr(slack_tasks.relay_text_product, "delay", sent.append)
    stream, _ = RelayStream.objects.get_or_create(code=RelayStream.Code.ALERTS)
    stream.product_types = ["FTM"]
    stream.save()
    _data, text, meta = _wire("ftm_sample")
    assert nwws_listener._handle_text(text, meta) == "FTM stored"
    assert sent == [TextProduct.objects.get(product_type="FTM").id]


def test_a_pushed_ahd_keeps_its_offices():
    _data, text, meta = _wire("ahd_nwc_sample")
    kind, product = nwws_text.store(text, meta)
    assert kind == "ahd" and product.office is None
    assert product.attn_offices == outlooks.attn_offices(product.product_text)


def test_backstop_polls_only_while_nwws_pushes():
    assert nwws_text.poll_due("lsr") and nwws_text.poll_due("lsr")  # NWWS-OI down
    _nwws_up()
    assert nwws_text.poll_due("lsr") and not nwws_text.poll_due("lsr")
    assert nwws_text.poll_due("text") and not nwws_text.poll_due("text")
    _nwws_up(age=600)  # the nwws service stopped refreshing its status
    assert nwws_text.poll_due("lsr")


def test_text_task_keeps_graphical_hwos_while_nwws_pushes(monkeypatch):
    _nwws_up()
    nwws_text.poll_due("text")  # this hour's backstop has run
    monkeypatch.setattr(tasks, "_client", lambda feed: object())
    monkeypatch.setattr(lsr, "ingest_text_products", lambda *a, **k: pytest.fail("polled"))
    monkeypatch.setattr(outlooks, "ingest_ahd", lambda *a, **k: pytest.fail("polled"))
    ghwo = []
    monkeypatch.setattr(outlooks, "ingest_ghwo", lambda client: ghwo.append(client))
    monkeypatch.setattr(tasks, "WeatherGovClient", lambda: "weather.gov")
    assert tasks.ingest_text_products() == 0
    assert ghwo == ["weather.gov"]


def test_lsr_task_skips_the_api_while_nwws_pushes(monkeypatch):
    _nwws_up()
    nwws_text.poll_due("lsr")
    monkeypatch.setattr(tasks, "_client", lambda feed: pytest.fail("polled"))
    assert tasks.ingest_lsr() == 0
