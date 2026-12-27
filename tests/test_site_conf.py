"""Site settings in the database (apps.core.conf; owner request 2026-12-27)."""

import io
from datetime import timedelta

import pytest
from django.conf import settings as dj_settings
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.utils import timezone

from apps.core import conf
from apps.core.crypto import decrypt
from apps.core.models import EnvSeen, SiteSetting, SiteSettingHistory

pytestmark = pytest.mark.django_db

DERIVED = [
    "SECURE_PROXY_SSL_HEADER",
    "SESSION_COOKIE_SECURE",
    "CSRF_COOKIE_SECURE",
    "ACCOUNT_DEFAULT_HTTP_PROTOCOL",
    "ALLAUTH_TRUSTED_PROXY_COUNT",
    "SECURE_CSP",
    "SECURE_CSP_REPORT_ONLY",
    "EMAIL_CONFIGURED",
    "MFA_ALLOW_UNVERIFIED_EMAIL",
    "DEFAULT_FROM_EMAIL",
    "MAILERS",
]


@pytest.fixture
def live(monkeypatch):
    """Database settings on, with this process's state and Django settings put back after."""
    names = [s.name for s in conf.SETTINGS if s.attr] + DERIVED
    saved = {n: getattr(dj_settings, n, None) for n in names}
    for s in conf.SETTINGS:
        monkeypatch.delenv(s.env, raising=False)
    monkeypatch.setattr(dj_settings, "CONF_FROM_DB", True, raising=False)
    conf._state.update(version=None, checked=0.0, boot=None, sources={})
    yield monkeypatch
    conf._state.update(version=None, checked=0.0, boot=None, sources={})
    for n, v in saved.items():
        setattr(dj_settings, n, v)
    import logging

    logging.getLogger().setLevel("INFO")


def source(name):
    return {s.name: src for s, _v, src in conf.current()}[name]


def value(name):
    return {s.name: v for s, v, _src in conf.current()}[name]


# --- which value counts -------------------------------------------------------------------


def test_default_then_database(live):
    assert source("RELAY_DOWNTIME_MINUTES") == "default"
    conf.save("RELAY_DOWNTIME_MINUTES", 42)
    conf.load(force=True)
    assert dj_settings.RELAY_DOWNTIME_MINUTES == 42
    assert source("RELAY_DOWNTIME_MINUTES") == "database"
    conf.unset("RELAY_DOWNTIME_MINUTES")
    conf.load(force=True)
    assert source("RELAY_DOWNTIME_MINUTES") == "default"


def test_last_modified_wins_between_env_and_database(live):
    live.setenv("RELAY_DOWNTIME_MINUTES", "20")
    conf.load(force=True)
    assert source("RELAY_DOWNTIME_MINUTES") == "env"

    conf.save("RELAY_DOWNTIME_MINUTES", 30)  # saved after the env value was seen: it wins
    conf.load(force=True)
    assert value("RELAY_DOWNTIME_MINUTES") == 30 and source("RELAY_DOWNTIME_MINUTES") == "database"

    # The env file changes later (a redeploy): the env counts again.
    SiteSetting.objects.filter(key="conf.RELAY_DOWNTIME_MINUTES").update(
        updated_at=timezone.now() - timedelta(minutes=5)
    )
    live.setenv("RELAY_DOWNTIME_MINUTES", "25")
    assert source("RELAY_DOWNTIME_MINUTES") == "env"
    assert EnvSeen.objects.get(name="RELAY_DOWNTIME_MINUTES").fingerprint != "25"  # keyed hash


def test_the_same_env_value_doesnt_reset_its_age(live):
    live.setenv("NWS_USER_AGENT", "sss (ops@example.org)")
    conf.load(force=True)
    first = EnvSeen.objects.get(name="NWS_USER_AGENT").first_seen_at
    conf.load(force=True)
    assert EnvSeen.objects.get(name="NWS_USER_AGENT").first_seen_at == first


# --- applying ---------------------------------------------------------------------------------


def test_derived_settings_follow(live):
    conf.save("BEHIND_TLS_PROXY", True)
    conf.save("CSP_MODE", "enforce")
    conf.save("EMAIL_HOST", "smtp.example.org")
    conf.save("EMAIL_HOST_PASSWORD", "hunter2")
    conf.load(force=True)
    assert dj_settings.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
    assert dj_settings.SESSION_COOKIE_SECURE and dj_settings.CSRF_COOKIE_SECURE
    assert dj_settings.SECURE_CSP and dj_settings.SECURE_CSP_REPORT_ONLY == {}
    options = dj_settings.MAILERS["default"]["OPTIONS"]
    assert options["host"] == "smtp.example.org" and options["password"] == "hunter2"
    assert dj_settings.EMAIL_CONFIGURED and not dj_settings.MFA_ALLOW_UNVERIFIED_EMAIL


def test_secrets_are_stored_encrypted(live):
    conf.save("EMAIL_HOST_PASSWORD", "hunter2")
    row = SiteSetting.objects.get(key="conf.EMAIL_HOST_PASSWORD")
    assert row.is_secret and row.value != "hunter2" and decrypt(row.value) == "hunter2"
    assert "replaces env EMAIL_HOST_PASSWORD" in row.description


def test_other_processes_reload_on_the_version_bump(live):
    conf.load(force=True)
    SiteSetting.objects.create(key="conf.ERRORLOG_KEEP", value=777)  # another process saved
    conf.load()
    assert dj_settings.ERRORLOG_KEEP != 777  # no signal yet: nothing re-read
    conf.bump()
    conf._state["checked"] = 0.0
    conf.load()
    assert dj_settings.ERRORLOG_KEEP == 777


def test_invalid_values_are_refused():
    with pytest.raises(conf.InvalidValue):
        conf.parse(conf.BY_NAME["LOCAL_NETWORKS"], "10.0.0.0/8, not-a-net")
    with pytest.raises(conf.InvalidValue):
        conf.parse(conf.BY_NAME["RADAR_OPACITY"], "3")
    with pytest.raises(conf.InvalidValue):
        conf.parse(conf.BY_NAME["NWS_API_BASE"], "ftp://x")
    assert conf.parse(conf.BY_NAME["NWS_API_BASE"], "https://api.example.org/") == (
        "https://api.example.org"
    )


# --- history ----------------------------------------------------------------------------------


def test_history_records_app_and_sql_changes_with_secrets_masked(live, django_user_model):
    admin = django_user_model.objects.create_superuser("root", "r@example.org", "pw")
    conf.save("RELAY_DOWNTIME_MINUTES", 30, admin)
    conf.save("EMAIL_HOST_PASSWORD", "hunter2", admin)
    with connection.cursor() as cursor:  # a DBA's change with SQL, in a session of their own
        cursor.execute("SELECT set_config('sss.app_user', '', true)")
        cursor.execute(
            "UPDATE core_site_setting SET value = '45' WHERE key = 'conf.RELAY_DOWNTIME_MINUTES'"
        )
    conf.unset("RELAY_DOWNTIME_MINUTES", admin)
    rows = list(SiteSettingHistory.objects.order_by("id"))
    assert [(r.key, r.action) for r in rows] == [
        ("conf.RELAY_DOWNTIME_MINUTES", "insert"),
        ("conf.EMAIL_HOST_PASSWORD", "insert"),
        ("conf.RELAY_DOWNTIME_MINUTES", "update"),
        ("conf.RELAY_DOWNTIME_MINUTES", "delete"),
    ]
    assert rows[0].new_value == 30 and rows[0].app_user_id == admin.pk
    assert rows[1].new_value == "***"  # never the secret
    assert (rows[2].old_value, rows[2].new_value) == (30, 45)
    assert rows[2].app_user_id is None and rows[2].db_user  # SQL: the database login only
    assert rows[3].app_user_id == admin.pk


# --- the command line -----------------------------------------------------------------------


def run(*args):
    out = io.StringIO()
    call_command("config", *args, stdout=out)
    return out.getvalue()


def test_command_line(live):
    assert "RELAY_DOWNTIME_MINUTES" in run("list", "--group", "NWS")
    assert "saved: 33" in run("set", "relay_downtime_minutes", "33")
    assert "[database]" in run("get", "RELAY_DOWNTIME_MINUTES")
    out = run("set", "EMAIL_HOST_PASSWORD", "hunter2")
    assert "hunter2" not in out and "***" in out
    assert "hunter2" not in run("list") and "hunter2" not in run("history")
    assert "database value removed" in run("unset", "RELAY_DOWNTIME_MINUTES")
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        run("set", "RADAR_OPACITY", "9")


# --- Config → Site settings ------------------------------------------------------------------


@pytest.fixture
def root(django_user_model):
    user = django_user_model.objects.create_superuser("root", "r@example.org", "pw")
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.urls("spotter.urls_admin")
def test_page_is_for_superusers_only(live, django_user_model):
    staff = django_user_model.objects.create_user("staff", "s@example.org", "pw", is_staff=True)
    client = Client()
    client.force_login(staff)
    assert client.get("/config/site-settings/").status_code == 403


@pytest.mark.urls("spotter.urls_admin")
def test_saving_a_group_stores_only_what_changed(live, root):
    live.setenv("NWS_USER_AGENT", "sss (ops@example.org)")
    page = root.get("/config/site-settings/")
    assert page.status_code == 200 and "from the env file (NWS_USER_AGENT)" in page.content.decode()
    group = conf.BY_NAME["NWS_USER_AGENT"].group
    form = {f"v_{r.name}": conf.show(r, v) for r, v, _ in conf.current() if r.group == group}
    form.update(group=group, v_RELAY_DOWNTIME_MINUTES="40")
    root.post("/config/site-settings/", form)
    stored = set(SiteSetting.objects.filter(key__startswith="conf.").values_list("key", flat=True))
    assert stored == {"conf.RELAY_DOWNTIME_MINUTES"}  # the env value wasn't copied in
    assert source("NWS_USER_AGENT") == "env"
    form["reset_RELAY_DOWNTIME_MINUTES"] = "on"
    root.post("/config/site-settings/", form)
    assert not SiteSetting.objects.filter(key="conf.RELAY_DOWNTIME_MINUTES").exists()


@pytest.mark.urls("spotter.urls_admin")
def test_allowed_hosts_cant_lock_you_out(live, root, settings):
    settings.ALLOWED_HOSTS = ["testserver", "admin.example.org"]
    group = conf.BY_NAME["ALLOWED_HOSTS"].group
    response = root.post(
        "/config/site-settings/",
        {"group": group, "v_ALLOWED_HOSTS": "admin.example.org"},
        follow=True,
    )
    assert "would lock you out" in response.content.decode()
    assert not SiteSetting.objects.filter(key="conf.ALLOWED_HOSTS").exists()


@pytest.mark.urls("spotter.urls_admin")
def test_secret_left_blank_is_kept(live, root):
    conf.save("EMAIL_HOST_PASSWORD", "hunter2")
    group = conf.BY_NAME["EMAIL_HOST_PASSWORD"].group
    root.post("/config/site-settings/", {"group": group, "v_EMAIL_HOST_PASSWORD": ""})
    row = SiteSetting.objects.get(key="conf.EMAIL_HOST_PASSWORD")
    assert decrypt(row.value) == "hunter2"
    assert "hunter2" not in root.get("/config/site-settings/").content.decode()


# --- middleware that used to read its settings once --------------------------------------------


def test_trusted_origins_and_hsts_apply_without_a_restart(settings):
    from django.http import HttpResponse
    from django.test import RequestFactory

    from apps.core.middleware import LiveCsrfViewMiddleware, LiveSecurityMiddleware

    csrf = LiveCsrfViewMiddleware(lambda r: HttpResponse())
    settings.CSRF_TRUSTED_ORIGINS = ["https://a.example.org"]
    request = RequestFactory().get("/")
    csrf.process_view(request, lambda r: None, (), {})
    assert csrf.csrf_trusted_origins_hosts == ["a.example.org"]
    settings.CSRF_TRUSTED_ORIGINS = ["https://b.example.org"]
    csrf.process_view(request, lambda r: None, (), {})
    assert csrf.csrf_trusted_origins_hosts == ["b.example.org"]

    security = LiveSecurityMiddleware(lambda r: HttpResponse())
    settings.SECURE_HSTS_SECONDS = 3600
    secure = RequestFactory().get("/", secure=True)
    assert (
        "max-age=3600"
        in security.process_response(secure, HttpResponse())["Strict-Transport-Security"]
    )
