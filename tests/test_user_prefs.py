"""Display settings kept with the account (FR-84)."""

import json
from pathlib import Path

import pytest

from apps.accounts import prefs
from apps.accounts.models import UserPreferences

from .test_reports import spotter  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JS = Path(__file__).resolve().parents[1] / "src" / "static" / "js"


def page_prefs(client, path="/"):
    body = client.get(path).content.decode()
    if 'id="user-prefs"' not in body:
        return None
    start = body.index(">", body.index('id="user-prefs"')) + 1
    return json.loads(body[start : body.index("</script>", start)])


def post(client, changes):
    return client.post(
        "/accounts/prefs/", json.dumps({"changes": changes}), content_type="application/json"
    )


def test_saved_settings_come_back_on_every_page(client, spotter):  # noqa: F811
    client.force_login(spotter)
    assert page_prefs(client) == {
        "sync": True,
        "reset": "",
        "data": {},
        "url": "/accounts/prefs/",
    }
    r = post(client, {"sss.map.prefs": {"radar": True, "theme": "light"}})
    assert r.status_code == 200 and r.json() == {"ok": True, "saved": True}
    post(client, {"sss.panes.home": {"cols": [1, 2, 1], "rows": [1, 0.2], "min": {}}})
    data = page_prefs(client)["data"]
    assert data["sss.map.prefs"] == {"radar": True, "theme": "light"}
    assert set(data) == {"sss.map.prefs", "sss.panes.home"}
    post(client, {"sss.panes.home": None})  # null forgets one
    assert set(page_prefs(client)["data"]) == {"sss.map.prefs"}


def test_signed_out_pages_carry_none(client):
    assert page_prefs(client, "/accounts/login/") is None


def test_rejects_unknown_large_and_bad_input(client, spotter):  # noqa: F811
    client.force_login(spotter)
    assert post(client, {"evil": 1}).status_code == 400
    assert post(client, {"sss.map.prefs": "x" * (prefs.MAX_BYTES + 10)}).status_code == 400
    assert (
        client.post("/accounts/prefs/", "nope", content_type="application/json").status_code == 400
    )
    assert client.get("/accounts/prefs/").status_code == 405
    assert not UserPreferences.objects.filter(user=spotter, data__has_key="evil").exists()
    client.logout()
    assert post(client, {"sss.map.prefs": {}}).status_code == 302  # sign in first


def test_reset_and_device_only(client, spotter):  # noqa: F811
    client.force_login(spotter)
    post(client, {"sss.map.prefs": {"radar": True}})
    page = client.get("/accounts/profile/").content.decode()
    assert "Display settings" in page and "saved with your account" in page

    client.post("/accounts/prefs/manage/", {"action": "reset"})
    got = page_prefs(client)
    assert got["data"] == {} and got["reset"]  # browsers drop their copies once

    client.post("/accounts/prefs/manage/", {"action": "sync", "sync": "0"})
    assert page_prefs(client)["sync"] is False
    assert post(client, {"sss.map.prefs": {"radar": True}}).json()["saved"] is False
    assert UserPreferences.objects.get(user=spotter).data == {}
    assert "kept on each device" in client.get("/accounts/profile/").content.decode()

    client.post("/accounts/prefs/manage/", {"action": "sync", "sync": "1"})
    assert page_prefs(client)["sync"] is True


def test_removed_account_loses_its_settings(spotter):  # noqa: F811
    from apps.accounts import removal

    prefs.save(spotter, {"sss.reports.filter": {"hours": "6"}})
    removal._sign_in_data(spotter)
    assert not UserPreferences.objects.exists()


def test_pages_use_the_shared_store():
    """Every page setting goes through prefs.js, under a name the server accepts."""
    for name in ("live-map.js", "report-filter.js", "panes.js"):
        src = (JS / name).read_text()
        assert "localStorage" not in src, name
        assert "sssPrefs.get(" in src and "sssPrefs.set(" in src, name
    known = (JS / "prefs.js").read_text()
    for key in prefs.KEYS:
        assert f'"{key}"' in known, key
