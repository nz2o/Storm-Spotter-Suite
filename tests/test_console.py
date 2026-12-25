"""Admin-service configuration pages."""

import pytest
import respx
from django.contrib.auth import get_user_model

from apps.alerts.models import Office, Zone
from apps.core.crypto import decrypt
from apps.slack import relay
from apps.slack.models import RelayStream, SlackConfig, SlackPost
from tests.conftest import load_fixture
from tests.test_ingest_relay import FakeBot

pytestmark = [pytest.mark.django_db, pytest.mark.urls("spotter.urls_admin")]

PAGES = ["/config/status/", "/config/streams/", "/config/cwas/"]


@pytest.mark.parametrize("url", PAGES)
def test_pages_render_for_staff(admin_client, url):
    response = admin_client.get(url)
    assert response.status_code == 200
    assert b"htmx.min.js" in response.content


@pytest.mark.parametrize("url", PAGES)
def test_pages_require_staff(client, url):
    user = get_user_model().objects.create_user("plain", password="x-very-long-pass-1")
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 302 and "/login/" in response["Location"]


def test_slack_streams_page_sections(admin_client):
    page = admin_client.get("/config/streams/").content.decode()
    for section in ("Delivery Configuration", "CWA Streams", "National Streams", "Test messages"):
        assert section in page
    assert page.index("Delivery Configuration") < page.index("CWA Streams")
    assert page.index("National Streams") < page.index("Test messages")
    cwa = page[page.index('id="cwa-streams"') : page.index('id="national-streams"')]
    assert "stream-alerts" in cwa and "stream-lsr" in cwa and "stream-spc" not in cwa
    # The old tabs open their section here.
    assert (
        admin_client.get("/config/slack/")["Location"] == "/config/streams/?open=delivery#delivery"
    )
    assert admin_client.get("/config/test-messages/")["Location"] == (
        "/config/streams/?open=test-messages#test-messages"
    )


def test_save_slack_settings_encrypts_token(admin_client):
    response = admin_client.post(
        "/config/slack/", {"delivery_method": "bot", "bot_token": "xoxb-1-2-abc"}
    )
    assert response.status_code == 302
    assert response["Location"] == "/config/streams/?open=delivery#delivery"
    config = SlackConfig.objects.get(id=1)
    assert "xoxb" not in config.bot_token_encrypted
    assert decrypt(config.bot_token_encrypted) == "xoxb-1-2-abc"


def test_verify_bot_token(admin_client, monkeypatch):
    admin_client.post("/config/slack/", {"delivery_method": "bot", "bot_token": "xoxb-1-2-abc"})
    monkeypatch.setattr(relay, "make_bot", lambda token: FakeBot())
    response = admin_client.post("/config/slack/verify/")
    assert b"Test WS" in response.content
    assert SlackConfig.objects.get(id=1).team_name == "Test WS"


def test_manifest_download(admin_client):
    response = admin_client.get("/config/slack/manifest.json?method=bot")
    assert response["Content-Disposition"].startswith("attachment")
    assert response.json()["oauth_config"]["scopes"]["bot"] == [
        "chat:write",
        "chat:write.public",
        "files:write",
    ]


def test_enabling_stream_sets_baseline_once(admin_client):
    data = {"is_enabled": "on", "channel_id": "c0abc", "product_types": ["HWO"]}
    response = admin_client.post("/config/streams/alerts/", data)
    assert b"baselined" in response.content
    stream = RelayStream.objects.get(code="alerts")
    assert stream.is_enabled and stream.channel_id == "C0ABC" and stream.product_types == ["HWO"]
    first_baseline = stream.baseline_at
    assert first_baseline is not None
    admin_client.post("/config/streams/alerts/", data)  # still enabled: baseline unchanged
    stream.refresh_from_db()
    assert stream.baseline_at == first_baseline


def test_stream_test_button_logs_post(admin_client, monkeypatch):
    monkeypatch.setattr(relay, "make_bot", lambda token: FakeBot())
    admin_client.post("/config/slack/", {"delivery_method": "bot", "bot_token": "xoxb-1-2-abc"})
    admin_client.post("/config/streams/alerts/", {"channel_id": "C0ABC"})
    response = admin_client.post("/config/streams/alerts/test/")
    assert b"Test message sent" in response.content
    assert SlackPost.objects.get(action="test").succeeded


def test_add_office_validates_live_and_sets_primary(admin_client):
    with respx.mock(base_url="https://api.weather.gov") as mock:
        mock.get("/offices/BMX").respond(200, json=load_fixture("nws/office_BMX.json"))
        mock.get("/offices/ZZZ").respond(404, json={"title": "Not Found"})
        ok = admin_client.post("/config/cwas/add/", {"code": "bmx"})
        bad = admin_client.post("/config/cwas/add/", {"code": "zzz"})
    assert b"Added BMX" in ok.content
    assert b"NWS has no office" in bad.content
    office = Office.objects.get(code="BMX")
    assert office.states == ["AL"]
    assert Zone.objects.filter(cwa="BMX").count() > 39

    admin_client.post("/config/cwas/BMX/primary/")
    office.refresh_from_db()
    assert office.is_selected and office.is_primary
    admin_client.post("/config/cwas/BMX/toggle/")
    office.refresh_from_db()
    assert not office.is_selected and not office.is_primary


def test_data_admin_links_to_config_console(admin_client):
    for url in ("/", "/core/retentionpolicy/"):
        content = admin_client.get(url).content.decode()
        assert 'id="console-links"' in content
        assert 'href="/config/status/"' in content


def test_admin_login_page_has_no_console_links(client):
    assert b'id="console-links"' not in client.get("/login/").content


def test_split_by_cwa_saves_per_cwa_channels(admin_client):
    from apps.slack.models import RelayStreamOffice

    for code in ("BMX", "HUN"):
        Office.objects.create(code=code, name=f"NWS {code}", is_selected=True)
    page = admin_client.get("/config/streams/").content.decode()
    assert 'name="cwa_BMX_channel"' in page and "Split by CWA" in page
    spc = page[page.index('id="stream-spc"') :]
    assert "Split by CWA" not in spc[: spc.index("</section>")]
    data = {"channel_id": "C0ALL", "split_by_cwa": "on", "cwa_BMX_channel": "c0bmx"}
    admin_client.post("/config/streams/alerts/", data)
    stream = RelayStream.objects.get(code="alerts")
    assert stream.split_by_cwa
    assert RelayStreamOffice.objects.get(stream=stream, office_id="BMX").channel_id == "C0BMX"
    assert not RelayStreamOffice.objects.filter(office_id="HUN").exists()  # blank: none
    bad = admin_client.post("/config/streams/alerts/", {**data, "cwa_HUN_channel": "x1"})
    assert b"Channel IDs start with C" in bad.content
    # The card htmx swaps back in has no inline script (its nonce wouldn't match the page's,
    # so the CSP would block it): the checkbox shows the rows through actions.js.
    card = bad.content.decode()
    assert "<script" not in card
    assert 'data-shows=".cwa-split"' in card and 'class="cwa-split"' in card


def test_stream_test_button_posts_to_each_cwa_channel(admin_client, monkeypatch):
    bot = FakeBot()
    monkeypatch.setattr(relay, "make_bot", lambda token: bot)
    Office.objects.create(code="BMX", name="NWS BMX", is_selected=True)
    admin_client.post("/config/slack/", {"delivery_method": "bot", "bot_token": "xoxb-1-2-abc"})
    admin_client.post(
        "/config/streams/lsr/",
        {"channel_id": "C0ALL", "split_by_cwa": "on", "cwa_BMX_channel": "C0BMX"},
    )
    response = admin_client.post("/config/streams/lsr/test/")
    assert b"Default: sent" in response.content and b"BMX: sent" in response.content
    assert [c[1] for c in bot.calls if c[0] == "post"] == ["C0ALL", "C0BMX"]
