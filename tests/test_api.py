"""The read-only API and per-person API keys (FR-123, FR-124; owner decisions 2026-12-21):
the Developer role, Config → API (off / administrators only / developers, rate limits),
storm reports and nets read as the key's owner."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.accounts import approval
from apps.accounts.models import User
from apps.api import config, keys
from apps.api.models import ApiKey
from apps.nets import service
from apps.reports.models import CasualtyReport

from .test_nets import make_report, no_geocode, office, person, start  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


def developer(name="dev", call="KD4DEV"):
    user = person(name, call)
    approval.set_developer(user, None, True)
    return user


def admin(name="boss", call="K4BOS"):
    user = person(name, call)
    user.groups.add(Group.objects.get_or_create(name="administrator")[0])
    return user


def mode(value, **more):
    config.save({"mode": value, **more})


def auth(key):
    return {"HTTP_AUTHORIZATION": f"Bearer {key}"}


# --- keys -------------------------------------------------------------------------------------


def test_who_may_make_keys():
    dev, plain, boss = developer(), person("pat", "KD4PAT"), admin()
    mode("off")
    assert "turned off" in keys.why_not(dev)
    with pytest.raises(keys.ApiKeyProblem):
        keys.create(dev, "x", ["reports"])
    mode("admins")
    assert "only administrators" in keys.why_not(dev) and keys.may_use(boss)
    mode("developers")
    assert keys.may_use(dev) and keys.may_use(boss) and not keys.may_use(plain)
    assert "Developer role" in keys.why_not(plain)

    row, key = keys.create(dev, "  County   EOC ", ["reports", "bogus"], 30)
    assert key.startswith("sss_") and row.prefix == key[:12] and row.name == "County EOC"
    assert row.scopes == ["reports"] and row.key_hash != key and key not in row.key_hash
    assert timedelta(days=29) < row.expires_at - timezone.now() <= timedelta(days=30)
    with pytest.raises(keys.ApiKeyProblem, match="Choose what"):
        keys.create(dev, "x", [])
    config.save({"max_keys": 1})
    with pytest.raises(keys.ApiKeyProblem, match="revoke one"):
        keys.create(dev, "second", ["nets"])
    config.save({"max_days": 90})
    assert [d for d, _ in config.expiry_choices()] == [30, 90]


def test_a_key_stops_working():
    mode("developers")
    dev = developer()
    row, key = keys.create(dev, "k", ["reports"])
    assert keys.check(key, "reports") == row
    with pytest.raises(keys.ApiKeyProblem) as exc:
        keys.check(key, "nets")
    assert exc.value.status == 403
    with pytest.raises(keys.ApiKeyProblem) as exc:
        keys.check("sss_nope", "reports")
    assert exc.value.status == 401
    approval.set_developer(dev, None, False)  # lost the role: 403, not revoked
    with pytest.raises(keys.ApiKeyProblem) as exc:
        keys.check(key, "reports")
    assert exc.value.status == 403
    approval.set_developer(dev, None, True)
    User.objects.filter(pk=dev.pk).update(is_active=False)  # suspended
    with pytest.raises(keys.ApiKeyProblem):
        keys.check(key, "reports")
    User.objects.filter(pk=dev.pk).update(is_active=True)
    ApiKey.objects.filter(pk=row.pk).update(expires_at=timezone.now())
    with pytest.raises(keys.ApiKeyProblem, match="expired"):
        keys.check(key, "reports")
    ApiKey.objects.filter(pk=row.pk).update(expires_at=None)
    keys.revoke(row, dev)
    with pytest.raises(keys.ApiKeyProblem, match="revoked"):
        keys.check(key, "reports")


# --- the API ----------------------------------------------------------------------------------


@pytest.fixture
def dev_key():
    mode("developers")
    dev = developer()
    return dev, keys.create(dev, "script", ["reports", "nets"])[1]


def test_index_header_url_key_and_no_session(client, dev_key):
    dev, key = dev_key
    data = client.get("/api/v1/", **auth(key)).json()
    assert data["user"] == "dev" and data["key"]["scopes"] == ["nets", "reports"]
    assert client.get(f"/api/v1/?key={key}").status_code == 401  # not allowed by default
    config.save({"key_in_url": True})
    assert client.get(f"/api/v1/?key={key}").status_code == 200
    client.force_login(dev)  # a browser session alone is no key
    assert client.get("/api/v1/").status_code == 401
    mode("off")
    assert client.get("/api/v1/", **auth(key)).status_code == 404
    assert ApiKey.objects.get().last_used_at is not None


def test_rate_limit(client, dev_key):
    _, key = dev_key
    config.save({"per_minute": 2})
    first = client.get("/api/v1/", **auth(key))
    assert first["X-RateLimit-Remaining"] == "1"
    client.get("/api/v1/", **auth(key))
    over = client.get("/api/v1/", **auth(key))
    assert over.status_code == 429 and 0 < int(over["Retry-After"]) <= 60


def test_reports_as_a_developer_get_the_public_details(client, dev_key):
    _, key = dev_key
    r = make_report(notes="tree down")
    CasualtyReport.objects.create(report=r, injuries=2)
    make_report(rejected_at=timezone.now(), rejected_reason="spam")
    data = client.get("/api/v1/reports?status=all", **auth(key)).json()
    assert data["count"] == 1  # rejected ones are only for the Report log
    got = data["reports"][0]
    assert got["id"] == str(r.public_id) and got["hazard"] == "Hail" and got["notes"] == "tree down"
    assert "phone" not in got and "injuries" not in got and "reason" not in got
    assert got["observed_at"].endswith(("-06:00", "-05:00", "+00:00"))
    csv = client.get("/api/v1/reports.csv", **auth(key)).content.decode()
    assert "Hail" in csv and "Phone" not in csv.splitlines()[0]
    geo = client.get("/api/v1/reports.geojson", **auth(key)).json()
    assert "phone" not in geo["features"][0]["properties"]
    one = client.get(f"/api/v1/reports/{r.public_id}", **auth(key)).json()
    assert one["id"] == str(r.public_id)


def test_reports_for_public_safety_and_since(client):
    mode("developers")
    ema = developer("ema", "K4EMA")
    ema.groups.add(Group.objects.get_or_create(name="public_safety")[0])
    key = keys.create(ema, "dispatch", ["reports"])[1]
    old = make_report()
    type(old).objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=2))
    new = make_report()
    CasualtyReport.objects.create(report=new, injuries=1)
    got = client.get("/api/v1/reports", **auth(key)).json()["reports"]
    assert {r["id"] for r in got} == {str(old.public_id), str(new.public_id)}
    assert "phone" in got[0] and "injuries" in got[0]
    since = (timezone.now() - timedelta(hours=1)).isoformat()
    got = client.get("/api/v1/reports", {"since": since}, **auth(key)).json()
    assert [r["id"] for r in got["reports"]] == [str(new.public_id)]
    assert got["reports"][0]["injuries"] == 1
    assert client.get("/api/v1/reports?since=soon", **auth(key)).status_code == 400
    assert client.get("/api/v1/nets", **auth(key)).status_code == 403  # not in its scopes


def test_nets_roster_and_log(client, office, dev_key):  # noqa: F811
    _, key = dev_key
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    service.check_in(net, ncs, "KD4PAT", kind="mobile")
    service.check_in(net, ncs, "N4XYZ")
    listed = client.get("/api/v1/nets", **auth(key)).json()
    assert listed["count"] == 1
    assert (listed["nets"][0]["check_ins"], listed["nets"][0]["stations"]) == (2, 2)
    assert client.get("/api/v1/nets?status=open", **auth(key)).json()["count"] == 1
    old = client.get("/api/v1/nets?from=2020-01-01&to=2020-01-31", **auth(key)).json()
    assert old["count"] == 0
    one = client.get(f"/api/v1/nets/{net.pk}", **auth(key)).json()
    assert [s["callsign"] for s in one["roster"]] == ["KD4PAT", "N4XYZ"]
    assert one["ncs"][0]["callsign"] == "K4NCS"
    assert any(e["kind"] == "check_in" and e["station"] == "N4XYZ" for e in one["log"])
    roster = client.get(f"/api/v1/nets/{net.pk}/roster.csv", **auth(key)).content.decode()
    assert "KD4PAT" in roster and roster.startswith("\ufeffcallsign")
    log = client.get(f"/api/v1/nets/{net.pk}/log.csv", **auth(key)).content.decode()
    assert "N4XYZ" in log
    assert client.get("/api/v1/nets/99999", **auth(key)).status_code == 404


# --- pages ------------------------------------------------------------------------------------


def test_key_page_shows_a_new_key_once(client):
    mode("developers")
    dev = developer()
    client.force_login(dev)
    assert client.get("/accounts/api-keys/").status_code == 200
    client.post("/accounts/api-keys/new/", {"name": "sheet", "scopes": ["nets"], "days": "0"})
    page = client.get("/accounts/api-keys/").content.decode()
    row = ApiKey.objects.get()
    assert row.prefix in page and "shown <b>only this once</b>" in page
    assert "only this once" not in client.get("/accounts/api-keys/").content.decode()
    client.post(f"/accounts/api-keys/{row.pk}/revoke/")
    row.refresh_from_db()
    assert row.revoked_at and row.revoked_by == dev
    plain = person("pat", "KD4PAT")
    client.force_login(plain)
    assert client.get("/accounts/api-keys/").status_code == 403
    assert client.get("/api/").status_code == 200  # the documentation


@pytest.mark.urls("spotter.urls_admin")
def test_config_api_page(admin_client):
    dev = developer()
    mode("developers")
    row, _ = keys.create(dev, "eoc", ["reports"])
    page = admin_client.get("/config/api/").content.decode()
    assert "eoc" in page and row.prefix in page
    form = {"mode": "admins", "per_minute": "5", "per_day": "0", "max_keys": "3", "max_days": "90"}
    admin_client.post("/config/api/settings/", form)
    cfg = config.get()
    assert (cfg["mode"], cfg["per_minute"], cfg["per_day"], cfg["max_days"]) == ("admins", 5, 0, 90)
    admin_client.post(f"/config/api/keys/{row.pk}/revoke/")
    row.refresh_from_db()
    assert row.revoked_at is not None
    pat = person("pat", "KD4PAT")
    admin_client.post(f"/config/accounts/{pat.pk}/developer/", {"on": "1"})
    assert pat.groups.filter(name="developer").exists()
