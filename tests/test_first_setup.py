"""First-time setup (owner request 2026-12-27): generated keys, the one-time code, the
wizard, the setup gate and the DBA login."""

import base64
import hashlib
import hmac
import os
import stat
import time
from datetime import timedelta

import pytest
from django.conf import settings as dj_settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client
from django.utils import timezone

from apps.core import conf, dbroles, setup
from apps.core.models import SiteSetting
from spotter import keyfiles

pytestmark = pytest.mark.django_db

STRONG = "correct-horse-battery-staple-42"


@pytest.fixture
def keydir(tmp_path, monkeypatch):
    monkeypatch.setattr(keyfiles, "DIR", tmp_path)
    monkeypatch.setattr(keyfiles, "DB_DIR", tmp_path / "db")  # not there unless a test makes it
    for name in ("DJANGO_SECRET_KEY", "FIELD_ENCRYPTION_KEY", "POSTGRES_PASSWORD",
                 "SSS_DB_LOGIN", "DB_APP_LOGIN", "POSTGRES_APP_USER"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def gate(monkeypatch, keydir):
    """The setup gate on, for a new install (no setup state yet); put back afterwards."""
    monkeypatch.setattr(dj_settings, "SETUP_GATE", True, raising=False)
    saved = {n: getattr(dj_settings, n) for n in ("ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS")}
    setup._done_cache["done"] = False
    SiteSetting.objects.filter(key=setup.KEY).delete()
    cache.delete_many(["setup:tries:all", "setup:tries:ip:127.0.0.1"])
    yield monkeypatch
    setup._done_cache["done"] = False
    cache.delete_many(["setup:tries:all", "setup:tries:ip:127.0.0.1"])
    conf._state.update(version=None, checked=0.0, boot=None, sources={})
    for n, v in saved.items():
        setattr(dj_settings, n, v)


def code_now():
    lines = []
    code = setup.prepare(lines.append)
    assert code and code in "\n".join(lines)
    return code


# --- generated keys -----------------------------------------------------------------------


def test_ensure_makes_each_key_once(keydir):
    made = keyfiles.ensure(lambda _m: None)
    assert set(made) == {*keyfiles.GENERATORS, "redis.conf"}
    for name in made:
        assert stat.S_IMODE(os.stat(keydir / name).st_mode) == 0o400
    first = {n: keyfiles.read(n) for n in made}
    assert keyfiles.ensure(lambda _m: None) == []
    assert {n: keyfiles.read(n) for n in made} == first
    assert keyfiles.read("redis.conf") == f"requirepass {first['redis-password']}"
    # A Fernet key: 32 random bytes, URL-safe base64.
    assert len(base64.urlsafe_b64decode(first["field-encryption-key"])) == 32
    assert len(first["django-secret-key"]) >= 50


def test_env_values_win_over_files(keydir, monkeypatch):
    keyfiles.ensure(lambda _m: None)
    assert keyfiles.secret_key() == keyfiles.read("django-secret-key")
    assert keyfiles.source("DJANGO_SECRET_KEY", "django-secret-key") == "generated"
    monkeypatch.setenv("DJANGO_SECRET_KEY", "from-env")
    monkeypatch.setenv("POSTGRES_PASSWORD", "pg-env")
    assert keyfiles.secret_key() == "from-env"
    assert keyfiles.postgres_password() == "pg-env"
    assert keyfiles.source("DJANGO_SECRET_KEY", "django-secret-key") == "env file"


def test_no_key_files_means_env_only(keydir):
    assert keyfiles.secret_key() == ""
    assert keyfiles.redis_url("redis://redis:6379/0") == "redis://redis:6379/0"
    assert keyfiles.source("FIELD_ENCRYPTION_KEY", "field-encryption-key") == "missing"


def test_redis_url_gets_the_password_only_for_the_stacks_redis(keydir):
    keyfiles.replace("redis-password", "p/w+x")
    assert keyfiles.redis_url("redis://redis:6379/0") == "redis://:p%2Fw%2Bx@redis:6379/0"
    assert keyfiles.redis_url("redis://:own@redis:6379/0") == "redis://:own@redis:6379/0"
    assert keyfiles.redis_url("redis://cache.example:6379/0") == "redis://cache.example:6379/0"


# --- the one-time code --------------------------------------------------------------------


def test_new_install_gets_a_code_kept_as_a_hash(gate, keydir):
    code = code_now()
    assert len(setup.normalize(code)) == 25
    assert keyfiles.read(setup.CODE_FILE) == code
    state = SiteSetting.objects.get(key=setup.KEY).value
    assert code not in str(state)
    expected = hmac.new(
        dj_settings.SECRET_KEY.encode(), setup.normalize(code).encode(), hashlib.sha256
    ).hexdigest()
    assert state["code_hash"] == expected
    # The next start shows the same code; an old one is replaced.
    assert setup.prepare(lambda _m: None) == code
    later = timezone.now() + setup.CODE_TTL + timedelta(minutes=1)
    assert setup.prepare(lambda _m: None, now=later) != code


def test_code_without_a_keys_volume_still_prints(gate, monkeypatch):
    monkeypatch.setattr(keyfiles, "DIR", keyfiles.DIR / "missing")
    lines = []
    code = setup.prepare(lines.append)
    assert code in "\n".join(lines)
    assert setup.check_code(code, "127.0.0.1") == (True, "")


def test_existing_install_needs_no_setup(gate, keydir, django_user_model):
    django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    keyfiles.replace(setup.CODE_FILE, "OLD")
    assert setup.prepare(lambda _m: None) is None
    assert setup.is_complete()
    assert not (keydir / setup.CODE_FILE).exists()


def test_code_check_forgives_typing_and_limits_guesses(gate, keydir):
    code = code_now()
    typed = code.lower().replace("-", " ").replace("0", "o").replace("1", "l")
    assert setup.check_code(typed, "127.0.0.1") == (True, "")
    for _ in range(setup.MAX_TRIES_PER_IP):
        ok, message = setup.check_code("WRONG", "127.0.0.1")
        assert not ok and "isn't the setup code" in message
    ok, message = setup.check_code(code, "127.0.0.1")
    assert not ok and "Too many" in message
    # Another address isn't held up by this one.
    assert setup.check_code(code, "192.0.2.9") == (True, "")
    cache.delete("setup:tries:ip:192.0.2.9")


def test_finished_setup_retires_the_code(gate, keydir, django_user_model):
    code = code_now()
    user = django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    setup.complete(user)
    assert setup.is_complete()
    assert setup.code_token() is None
    ok, _ = setup.check_code(code, "127.0.0.1")
    assert not ok
    assert not (keydir / setup.CODE_FILE).exists()
    state = SiteSetting.objects.get(key=setup.KEY).value
    assert state["completed_by"] == "boss" and state["code_hash"] == ""


# --- the gate and the wizard --------------------------------------------------------------


@pytest.fixture
def admin_site(gate, settings):
    settings.SERVICE_ROLE = "admin"
    settings.ROOT_URLCONF = "spotter.urls_admin"
    return Client()


def test_public_site_is_closed_until_setup(gate, settings):
    settings.SERVICE_ROLE = "public"
    code_now()
    response = Client().get("/")
    assert response.status_code == 503
    assert b"being set up" in response.content
    assert Client().get("/healthz").status_code != 503


def test_admin_site_sends_everything_to_the_wizard(admin_site):
    code_now()
    response = admin_site.get("/console/status/")
    assert response.status_code == 302 and response["Location"] == "/setup/"
    assert admin_site.get("/setup/")["Location"] == "/setup/code/"
    # Without the code, no step opens.
    assert admin_site.get("/setup/site/")["Location"] == "/setup/"


def test_wrong_code_is_refused(admin_site):
    code_now()
    response = admin_site.post("/setup/code/", {"code": "AAAAA-AAAAA"})
    assert response.status_code == 400
    assert b"isn&#x27;t the setup code" in response.content


def test_wizard_walkthrough(admin_site, django_user_model):
    code = code_now()
    c = admin_site
    assert c.post("/setup/code/", {"code": code})["Location"] == "/setup/site/"
    assert c.get("/setup/site/").status_code == 200

    response = c.post(
        "/setup/site/",
        {
            "public_url": "https://spotter.example.org",
            "admin_url": "https://admin.example.org",
            "behind_proxy": "on",
            "tz": "America/Chicago",
        },
        HTTP_HOST="localhost",
    )
    assert response["Location"] == "/setup/admin/"
    values = {s.name: v for s, v, _src in conf.current()}
    assert values["PUBLIC_BASE_URL"] == "https://spotter.example.org"
    assert {"spotter.example.org", "admin.example.org", "localhost"} <= set(values["ALLOWED_HOSTS"])
    assert values["CSRF_TRUSTED_ORIGINS"] == [
        "https://spotter.example.org",
        "https://admin.example.org",
    ]
    assert values["BEHIND_TLS_PROXY"] is True and values["TRUSTED_PROXY_COUNT"] == 1

    # The first administrator: passwords must match and pass the validators.
    bad = c.post(
        "/setup/admin/",
        {"username": "boss", "email": "b@example.org", "password": "x", "password2": "y"},
    )
    assert bad.status_code == 200 and not django_user_model.objects.exists()
    response = c.post(
        "/setup/admin/",
        {"username": "boss", "email": "b@example.org", "password": STRONG, "password2": STRONG},
    )
    assert response["Location"] == "/setup/dba/"
    boss = django_user_model.objects.get(username="boss")
    assert boss.is_superuser and boss.groups.filter(name="administrator").exists()

    # Still inside the wizard after the login that creating the account did.
    assert c.post("/setup/dba/", {"skip": "1"})["Location"] == "/setup/email/"
    assert c.post("/setup/email/", {"skip": "1"})["Location"] == "/setup/nws/"
    assert c.post("/setup/nws/", {"contact": "(bad)"}).status_code == 200
    assert c.post("/setup/nws/", {"contact": "ops@example.org"})["Location"] == "/setup/people/"
    values = {s.name: v for s, v, _src in conf.current()}
    assert values["NWS_USER_AGENT"] == "storm-spotter-suite (ops@example.org)"
    # Then the guide, step by step, before the site opens; its Config links work for this
    # session (and only this one: see test_config_during_setup_is_the_wizards_session_only).
    from apps.core import setup_guide

    for slug in setup_guide.SLUGS:
        page = c.get(f"/setup/{slug}/")
        assert page.status_code == 200, slug
        assert "Next:" in page.content.decode()
    assert 'href="/setup/finish/">Open the site' in page.content.decode()
    assert c.get("/config/cwas/").status_code == 200
    assert not setup.is_complete()
    assert c.get("/setup/finish/").status_code == 200

    assert c.post("/setup/finish/")["Location"].endswith("/config/status/")
    assert setup.is_complete()
    # The code is useless now, even in a new browser.
    other = Client()
    assert other.post("/setup/code/", {"code": code})["Location"] == "/setup/"
    assert other.get("/setup/site/")["Location"] == "/setup/"


def test_policy_agreement_waits_until_after_the_wizard(admin_site, monkeypatch):
    """A new install has policies; the administrator the wizard creates is signed in, and
    the policy gate mustn't pull them out of the wizard."""
    from apps.accounts import policies

    monkeypatch.setattr(policies, "current_documents", lambda: ["privacy-policy"])
    code = code_now()
    admin_site.post("/setup/code/", {"code": code})
    admin_site.post(
        "/setup/admin/",
        {"username": "boss", "email": "b@example.org", "password": STRONG, "password2": STRONG},
    )
    assert admin_site.get("/setup/dba/").status_code == 200


def test_finish_needs_an_administrator(admin_site):
    code = code_now()
    admin_site.post("/setup/code/", {"code": code})
    response = admin_site.post("/setup/finish/")
    assert response["Location"] == "/setup/admin/"
    assert not setup.is_complete()


def test_new_code_shuts_out_old_sessions(admin_site):
    code = code_now()
    admin_site.post("/setup/code/", {"code": code})
    assert admin_site.get("/setup/site/").status_code == 200
    setup.prepare(lambda _m: None, now=timezone.now() + setup.CODE_TTL + timedelta(hours=1))
    assert admin_site.get("/setup/site/")["Location"] == "/setup/"


def test_rerun_needs_a_signed_in_superuser_and_their_password(admin_site, django_user_model):
    boss = django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    staff = django_user_model.objects.create_user("helper", "h@example.org", STRONG)
    setup.complete(boss)
    c = admin_site
    assert "/login/" in c.get("/setup/")["Location"]
    assert c.get("/setup/site/")["Location"] == "/setup/"
    c.force_login(staff)
    assert c.get("/setup/site/")["Location"] == "/setup/"
    c.force_login(boss)
    assert c.get("/setup/")["Location"] == "/setup/confirm/"
    assert c.get("/setup/site/")["Location"] == "/setup/"
    assert c.post("/setup/confirm/", {"password": "nope"}).status_code == 400
    assert c.post("/setup/confirm/", {"password": STRONG})["Location"] == "/setup/site/"
    assert c.get("/setup/site/").status_code == 200
    # The re-entered password is good for a while only.
    session = c.session
    session["setup_reauth_at"] = (timezone.now() - timedelta(minutes=16)).timestamp()
    session.save()
    assert c.get("/setup/site/")["Location"] == "/setup/"


def _signed_in_with_slack(client, user, ago):
    from allauth.account.internal.flows import login as flows

    session = client.session
    session[flows._AUTHENTICATION_METHODS_USER_SESSION_KEY] = str(user.pk)
    session[flows.AUTHENTICATION_METHODS_SESSION_KEY] = [
        {"method": "socialaccount", "at": time.time() - ago, "provider": "slack", "uid": "U1"}
    ]
    session.save()


def test_rerun_for_a_slack_only_superuser(admin_site, django_user_model, monkeypatch):
    """A Slack sign-in has no password to type: signing in with Slack again proves it."""
    from allauth.socialaccount.models import SocialAccount

    from apps.accounts import signin

    monkeypatch.setattr(signin, "provider_enabled", lambda pid: pid == "slack")
    boss = django_user_model.objects.create_user("slacker", "s@example.org", is_staff=True)
    boss.is_superuser = True
    boss.set_unusable_password()
    boss.save()
    SocialAccount.objects.create(user=boss, provider="slack", uid="U1")
    setup.complete(boss)
    c = admin_site
    c.force_login(boss)
    page = c.get("/setup/confirm/")
    body = page.content.decode()
    assert page.status_code == 200
    assert "Sign in with Slack again" in body and "/accounts/slack/login/" in body
    assert 'name="password"' not in body
    # Typing anything as a password gets nowhere.
    assert c.post("/setup/confirm/", {"password": ""}).status_code == 200
    assert c.get("/setup/site/")["Location"] == "/setup/"
    # A Slack sign-in from 10 minutes ago isn't fresh; one just now is.
    _signed_in_with_slack(c, boss, ago=600)
    assert c.get("/setup/confirm/").status_code == 200
    _signed_in_with_slack(c, boss, ago=5)
    assert c.get("/setup/confirm/")["Location"] == "/setup/site/"
    assert c.get("/setup/site/").status_code == 200


def test_setup_wizard_link_in_config_nav(admin_site, django_user_model):
    boss = django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    setup.complete(boss)
    admin_site.force_login(boss)
    body = admin_site.get("/config/status/").content.decode()
    menu = body.split("<summary>App Config</summary>", 1)[1].split("</details>", 1)[0]
    for label in ("Site settings", 'href="/setup/">Setup wizard', "Data admin", "Organizations"):
        assert label in menu


def test_wizard_posts_pass_csrf_over_https(admin_site, settings):
    """Browsers on a no-referrer page post with Origin "null" and no Referer, which
    Django's CSRF check refuses over HTTPS: the pages have to allow same-origin."""
    settings.ALLOWED_HOSTS = ["admin.example.org"]
    c = Client(enforce_csrf_checks=True, HTTP_HOST="admin.example.org")
    page = c.get("/setup/code/", secure=True)
    assert page["Referrer-Policy"] == "same-origin"
    token = page.cookies[dj_settings.CSRF_COOKIE_NAME].value
    origin = "https://admin.example.org"
    r = c.post(
        "/setup/code/",
        {"code": code_now(), "csrfmiddlewaretoken": token},
        secure=True,
        HTTP_ORIGIN=origin,
        HTTP_REFERER=origin + "/setup/code/",
    )
    assert r.status_code == 302 and r["Location"] == "/setup/site/"
    # What a no-referrer page made the browser send: refused.
    bad = Client(enforce_csrf_checks=True, HTTP_HOST="admin.example.org")
    bad.get("/setup/code/", secure=True)
    tok = bad.cookies[dj_settings.CSRF_COOKIE_NAME].value
    r = bad.post(
        "/setup/code/", {"code": "x", "csrfmiddlewaretoken": tok}, secure=True, HTTP_ORIGIN="null"
    )
    assert r.status_code == 403


def test_guide_steps_show_the_real_config_forms(admin_site, django_user_model):
    """Each guide item shows its Config section in the wizard page, forms and all; the
    forms post to Config, and say which step to come back to."""
    from apps.core import setup_guide

    boss = django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    setup.complete(boss)
    admin_site.force_login(boss)
    for step in setup_guide.GUIDE:
        page = admin_site.get(f"/setup/{step.slug}/")
        assert page.status_code == 200, step.slug
        body = page.content.decode()
        assert " ↗</a>" not in body  # no more open-in-a-new-tab links
        rows = next(c["rows"] for c in page.context if "guide" in c)
        for row in rows:
            assert row["html"], f"{step.slug}: {row['item'].label}"
            if row["item"].anchor:
                assert f'id="{row["item"].anchor}"' in row["html"]
        if "<form" in body:
            assert f'name="_wizard" value="{step.slug}"' in body
            assert 'action=""' not in body


def test_saving_in_the_wizard_comes_back_to_the_step(admin_site, django_user_model):
    from apps.alerts import wide

    boss = django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    setup.complete(boss)
    admin_site.force_login(boss)
    r = admin_site.post("/config/cwas/map-reach/", {"reach": "states", "_wizard": "cwas"})
    assert r["Location"] == "/setup/cwas/#map-reach"
    assert wide.reach() == "states"
    # Without the field, Config as before; a step that doesn't exist is ignored.
    r = admin_site.post("/config/cwas/map-reach/", {"reach": "cwas"})
    assert r["Location"] == "/config/cwas/#map-reach"
    r = admin_site.post("/config/cwas/map-reach/", {"reach": "cwas", "_wizard": "../x"})
    assert r["Location"] == "/config/cwas/#map-reach"
    # The message from the save shows on the step.
    page = admin_site.get("/setup/cwas/")
    assert "Map alerts:" in page.content.decode()


def test_config_during_setup_is_the_wizards_session_only(admin_site, django_user_model):
    code = code_now()
    boss = django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    # A superuser's session without the code: still sent to the wizard.
    other = Client()
    other.force_login(boss)
    assert other.get("/config/cwas/")["Location"] == "/setup/"
    assert other.get("/setup/people/")["Location"] == "/setup/"
    # The code alone (nobody signed in): the guide shows, Config doesn't.
    admin_site.post("/setup/code/", {"code": code})
    page = admin_site.get("/setup/people/")
    assert page.status_code == 200 and "Sign in as the administrator" in page.content.decode()
    assert admin_site.get("/config/cwas/")["Location"] == "/setup/"
    assert admin_site.get("/")["Location"] == "/setup/"  # the data admin stays shut


def test_every_step_is_a_link(admin_site):
    from apps.core import setup_views

    admin_site.post("/setup/code/", {"code": code_now()})
    body = admin_site.get("/setup/site/").content.decode()
    for key, label in setup_views.STEPS:
        if key != "site":
            assert f'href="/setup/{key}/">{label}' in body.replace("&#x27;", "'"), key
    assert setup_views.STEPS[-1][0] == "finish"


def test_guide_needs_a_signed_in_superuser_but_no_password(admin_site, django_user_model):
    boss = django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    staff = django_user_model.objects.create_user("helper", "h@example.org", STRONG)
    assert admin_site.get("/setup/people/")["Location"] == "/setup/"  # not set up yet
    setup.complete(boss)
    assert "/login/" in admin_site.get("/setup/people/")["Location"]
    admin_site.force_login(staff)
    assert "/login/" in admin_site.get("/setup/people/")["Location"]
    admin_site.force_login(boss)
    assert admin_site.get("/setup/people/").status_code == 200
    # The settings steps still want the password.
    assert admin_site.get("/setup/site/")["Location"] == "/setup/"


def test_existing_install_is_not_gated(gate, settings, django_user_model):
    settings.SERVICE_ROLE = "public"
    django_user_model.objects.create_superuser("boss", "b@example.org", STRONG)
    call_command("setup_prepare")
    assert Client().get("/healthz").status_code == 200
    assert Client().get("/").status_code != 503


# --- database logins ----------------------------------------------------------------------


def test_scram_verifier_matches_postgres_format():
    salt = b"0123456789abcdef"
    verifier = dbroles.scram_verifier("pencil", salt=salt)
    head, keys = verifier.split("$", 1)[1].split("$")
    assert verifier.startswith("SCRAM-SHA-256$4096:")
    assert head == f"4096:{base64.b64encode(salt).decode()}"
    stored, server = keys.split(":")
    assert len(base64.b64decode(stored)) == 32 and len(base64.b64decode(server)) == 32
    # Same password and salt, same verifier; another salt, another one.
    assert dbroles.scram_verifier("pencil", salt=salt) == verifier
    assert dbroles.scram_verifier("pencil") != verifier


@pytest.mark.parametrize(
    "name", ["postgres", "pg_monitor", "ab", "Bad-Name", "x; drop role spotter", "sss_readonly"]
)
def test_dba_names_are_checked(name):
    with pytest.raises(dbroles.RoleError):
        dbroles.create_dba(name, STRONG)


def test_dba_password_is_checked():
    for password in ("short", "sixteen chars ok?", "naïve-password-long-enough"):
        with pytest.raises(dbroles.RoleError):
            dbroles.create_dba("sss_test_dba", password)


def test_dba_and_readonly_roles():
    """Roles are cluster-wide, but CREATE ROLE is transactional: the test's rollback
    removes them."""
    if not dbroles.can_make_roles():
        pytest.skip("needs a superuser test login")
    name = "sss_test_dba"
    assert dbroles.create_dba(name, STRONG) == name
    dbroles.ensure_readonly_role()
    dbroles.create_dba(name, STRONG + "-again")  # running it again updates it
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolsuper, rolcanlogin, rolpassword LIKE 'SCRAM-SHA-256$%%' "
            "FROM pg_authid WHERE rolname = %s",
            [name],
        )
        assert cursor.fetchone() == (True, True, True)
        cursor.execute(
            "SELECT rolcanlogin FROM pg_roles WHERE rolname = %s", [dbroles.READONLY_ROLE]
        )
        assert cursor.fetchone() == (False,)
        cursor.execute(
            "SELECT has_table_privilege(%s, 'core_site_setting', 'SELECT'), "
            "has_table_privilege(%s, 'core_site_setting', 'UPDATE')",
            [dbroles.READONLY_ROLE, dbroles.READONLY_ROLE],
        )
        assert cursor.fetchone() == (True, False)


def test_rotate_passwords_needs_the_keys_service(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 10001)
    with pytest.raises(CommandError, match="keys"):
        call_command("rotate_passwords")


# --- the app's own login --------------------------------------------------------------------


def test_superuser_password_lives_apart(keydir):
    (keydir / "db").mkdir()
    keyfiles.ensure(lambda _m: None)
    assert (keydir / "db" / "postgres-password").exists()
    assert not (keydir / "postgres-password").exists()
    assert keyfiles.postgres_password() == keyfiles.read("postgres-password")


def test_superuser_password_moves_to_its_volume(keydir):
    keyfiles.ensure(lambda _m: None)  # the first layout: one volume
    first = (keydir / "postgres-password").read_text().strip()
    (keydir / "db").mkdir()
    keyfiles.ensure(lambda _m: None)
    assert not (keydir / "postgres-password").exists()
    assert (keydir / "db" / "postgres-password").read_text().strip() == first


def test_which_login_a_service_uses(keydir, monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "super")
    assert keyfiles.database_login("spotter") == ("spotter", "super")
    keyfiles.replace("app-db-password", "app-pw")
    assert keyfiles.database_login("spotter") == ("sss_app", "app-pw")
    monkeypatch.setenv("SSS_DB_LOGIN", "owner")
    assert keyfiles.database_login("spotter") == ("spotter", "super")
    monkeypatch.delenv("SSS_DB_LOGIN")
    monkeypatch.setenv("DB_APP_LOGIN", "false")
    assert keyfiles.database_login("spotter") == ("spotter", "super")


def _as_app(cursor, statement, params=None):
    cursor.execute("SET ROLE sss_app")
    try:
        cursor.execute(statement, params)
    finally:
        cursor.execute("RESET ROLE")


def test_app_login_owns_the_tables_but_isnt_a_superuser(keydir):
    """Roles are cluster-wide, but this all runs in the test's transaction: rolled back."""
    if not dbroles.can_make_roles():
        pytest.skip("needs a superuser test login")
    lines = []
    assert dbroles.ensure_app_role(lines.append)
    password = keyfiles.app_db_password()
    assert len(password) >= 24
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolcanlogin, rolbypassrls "
            "FROM pg_roles WHERE rolname = 'sss_app'"
        )
        assert cursor.fetchone() == (False, False, False, True, False)
        cursor.execute(
            "SELECT count(*) FILTER (WHERE pg_get_userbyid(c.relowner) <> 'sss_app') "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
            "AND c.relname NOT IN ('spatial_ref_sys')"
        )
        assert cursor.fetchone() == (0,)  # partitions included
        cursor.execute(
            "SELECT pg_get_userbyid(proowner) FROM pg_proc "
            "WHERE proname = 'core_site_setting_audit'"
        )
        assert cursor.fetchone() == ("sss_app",)
        # What the app does: read and write, new tables (migrations, partitions), and the
        # migrations' CREATE EXTENSION IF NOT EXISTS for extensions that are there.
        _as_app(cursor, "UPDATE core_site_setting SET description = description")
        _as_app(cursor, "CREATE TABLE public.zz_app_made (id int)")
        _as_app(cursor, "CREATE EXTENSION IF NOT EXISTS postgis")
        _as_app(cursor, "CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
        # What it can't: make logins, read password hashes, run programs on the server.
        for statement in (
            "CREATE ROLE zz_intruder LOGIN SUPERUSER",
            "SELECT rolpassword FROM pg_authid",
            "COPY (SELECT 1) TO PROGRAM 'true'",
        ):
            cursor.execute("SAVEPOINT denied")
            cursor.execute("SET ROLE sss_app")  # undone with the savepoint
            with pytest.raises(Exception, match="(?i)permission denied|must be superuser"):
                cursor.execute(statement)
            cursor.execute("ROLLBACK TO SAVEPOINT denied")
    # Running it again hands nothing more over; the password is kept.
    lines.clear()
    assert dbroles.ensure_app_role(lines.append)
    assert keyfiles.app_db_password() == password
    assert not any("now owns" in line for line in lines)


def test_app_login_can_be_turned_off(keydir, monkeypatch):
    monkeypatch.setenv("DB_APP_LOGIN", "false")
    lines = []
    assert not dbroles.ensure_app_role(lines.append)
    assert not keyfiles.app_db_password()
    assert "DB_APP_LOGIN is off" in lines[0]


def test_app_login_needs_a_keys_volume(keydir, monkeypatch):
    if not dbroles.can_make_roles():
        pytest.skip("needs a superuser test login")
    monkeypatch.setattr(keyfiles, "DIR", keydir / "missing")
    lines = []
    assert not dbroles.ensure_app_role(lines.append)
    assert not dbroles.role_exists("sss_app") or "no keys volume" in lines[-1]
