"""Fixes from the 2026-12 code review (most of these fail on the code before the fix; the
rest keep the fix itself from breaking something)."""

import httpcore
import pytest
from django.test import Client, RequestFactory, override_settings

from apps.accounts import policies
from apps.core import safe_fetch
from apps.reports import photos
from apps.uls import upload

PASSWORD = "pw-Abcdef-123"


@pytest.fixture
def member(django_user_model):
    return django_user_model.objects.create_user("memb", "m@example.org", PASSWORD)


@pytest.fixture
def staff(django_user_model):
    return django_user_model.objects.create_superuser("boss", "b@example.org", PASSWORD)


# --- pages that failed to render ------------------------------------------------------------


@pytest.mark.django_db
def test_passkey_list_renders(member):
    """allauth's template loads `humanize`, which wasn't installed: every signed-in user got
    a server error on Security → Passkeys."""
    client = Client()
    client.force_login(member)
    assert client.get("/accounts/2fa/webauthn/").status_code == 200


@pytest.mark.django_db
@override_settings(
    ROOT_URLCONF="spotter.urls_admin", SERVICE_ROLE="admin", PUBLIC_BASE_URL="https://pub.example"
)
@pytest.mark.parametrize("path", ["/accounts/profile/", "/places/home-work/", "/places/tracking/"])
def test_public_pages_on_the_admin_service_go_to_the_public_site(member, path):
    """They link to public-only pages, so on the admin service they failed to render."""
    client = Client()
    client.force_login(member)
    response = client.get(path + "?tab=1")
    assert response.status_code == 302
    assert response["Location"] == f"https://pub.example{path}?tab=1"


# --- redirects --------------------------------------------------------------------------------


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="spotter.urls_admin", SERVICE_ROLE="admin")
def test_admin_sign_in_does_not_redirect_off_site(staff):
    client = Client()
    client.force_login(staff)
    response = client.get("/login/?next=https://evil.example/")
    assert response.status_code == 302 and "evil.example" not in response["Location"]
    assert client.get("/login/?next=/config/").headers["Location"] == "/config/"


# --- client address and sign-in limits --------------------------------------------------------


def _request(xff="", remote="10.0.0.9"):
    meta = {"REMOTE_ADDR": remote}
    if xff:
        meta["HTTP_X_FORWARDED_FOR"] = xff
    return RequestFactory().get("/", **meta)


@pytest.mark.parametrize(
    "count,xff,expected",
    [
        (0, "1.2.3.4, 198.51.100.7", "10.0.0.9"),  # no proxy trusted: the header is ignored
        (1, "1.2.3.4, 198.51.100.7", "198.51.100.7"),  # the hop our proxy appended
        (2, "1.2.3.4, 198.51.100.7, 10.0.0.2", "198.51.100.7"),
        (2, "198.51.100.7", "10.0.0.9"),  # fewer hops than proxies: not trusted
        (1, "", "10.0.0.9"),  # straight to the app
    ],
)
def test_client_ip_follows_the_trusted_proxy_count(settings, count, xff, expected):
    settings.TRUSTED_PROXY_COUNT = count
    assert policies.client_ip(_request(xff)) == expected


@pytest.mark.parametrize(
    "env,expected",
    [({"DJANGO_BEHIND_TLS_PROXY": "true"}, 1), ({}, 0), ({"DJANGO_TRUSTED_PROXY_COUNT": "2"}, 2)],
)
def test_sign_in_limits_trust_the_proxy_by_default(env, expected):
    """allauth trusts no proxy unless told; behind ours it must, or the limits are shared."""
    import os
    import subprocess
    import sys

    clean = {k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")}
    code = "from spotter.settings import base; print(base.ALLAUTH_TRUSTED_PROXY_COUNT)"
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={**clean, "DJANGO_SECRET_KEY": "x", **env},
        capture_output=True, text=True, check=True, cwd="src",
    )  # fmt: skip
    assert done.stdout.strip() == str(expected)


@pytest.fixture
def fresh_limits():
    """allauth counts in the default (per-process) cache: start and end with none."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
def test_failed_sign_ins_from_one_visitor_do_not_lock_out_another(settings, member, fresh_limits):
    """Behind the proxy, every visitor had the proxy's address, so allauth's per-address
    limit on failed sign-ins was shared by the whole site."""
    settings.TRUSTED_PROXY_COUNT = settings.ALLAUTH_TRUSTED_PROXY_COUNT = 1
    proxy = {"REMOTE_ADDR": "10.0.0.2"}
    attacker = Client(**proxy, HTTP_X_FORWARDED_FOR="203.0.113.66")
    for _ in range(30):
        attacker.post(
            "/accounts/login/", {"login": "lockout-probe@example.org", "password": "wrong"}
        )
    blocked = attacker.post("/accounts/login/", {"login": member.email, "password": PASSWORD})
    assert blocked.status_code == 429  # the limit still works for the one who tripped it
    other = Client(**proxy, HTTP_X_FORWARDED_FOR="198.51.100.7")
    response = other.post("/accounts/login/", {"login": member.email, "password": PASSWORD})
    assert response.status_code == 302


# --- ULS hand uploads -------------------------------------------------------------------------


@pytest.mark.parametrize("token", ["../../etc/passwd", "", "a/b", "x" * 200])
def test_upload_paths_never_leave_the_folder(token):
    with pytest.raises(upload.UploadError):
        upload.received(token)
    with pytest.raises(upload.UploadError):
        upload.discard(token)


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="spotter.urls_admin", SERVICE_ROLE="admin")
def test_upload_piece_with_a_bad_token_is_refused_not_a_server_error(staff):
    from django.core.files.uploadedfile import SimpleUploadedFile

    client = Client()
    client.force_login(staff)
    response = client.post(
        "/config/uls/upload/not-a-real-token!/piece/",
        {"offset": "0", "piece": SimpleUploadedFile("p", b"abc")},
    )
    assert response.status_code in (404, 409)


# --- fetching what people point the server at (SSRF) ----------------------------------------


@pytest.fixture
def rebinding_dns(monkeypatch):
    """Public on the first lookup (the URL check), private after (the connection)."""
    calls = []

    def fake(host, port, *args, **kwargs):
        calls.append(host)
        ip = "93.184.215.14" if len(calls) == 1 else "10.0.0.5"
        return [(2, 1, 6, "", (ip, port))]

    monkeypatch.setattr(safe_fetch.socket, "getaddrinfo", fake)
    monkeypatch.setattr(photos.socket, "getaddrinfo", fake)
    connected = []

    def no_network(self, host, port, *args, **kwargs):
        connected.append(host)
        raise httpcore.ConnectError("no network in tests")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", no_network)
    return connected


def test_placefile_fetch_does_not_follow_a_rebound_name(rebinding_dns):
    with pytest.raises(safe_fetch.FetchError, match="public internet"):
        safe_fetch.get("https://pf.example/x.txt", 1000, "tests")
    assert rebinding_dns == []  # never connected


def test_photo_fetch_does_not_follow_a_rebound_name(rebinding_dns):
    with pytest.raises(photos.PhotoError, match="public internet"):
        photos.safe_get("https://pics.example/hail.jpg", 1000)
    assert rebinding_dns == []


def test_fetch_connects_to_the_address_it_checked(monkeypatch):
    monkeypatch.setattr(
        safe_fetch.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.215.14", 443))]
    )
    connected = []

    def record(self, host, port, *args, **kwargs):
        connected.append((host, port))
        raise httpcore.ConnectError("no network in tests")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", record)
    with pytest.raises(safe_fetch.FetchError, match="Couldn't download"):
        safe_fetch.get("https://pf.example/x.txt", 1000, "tests")
    assert connected == [("93.184.215.14", 443)]


# --- small things -----------------------------------------------------------------------------


def test_share_link_signatures_stay_sha1():
    """Django's salted_hmac default is moving to SHA-256; links already handed out must keep
    working, so the algorithm is pinned."""
    from django.utils.crypto import salted_hmac

    expected = salted_hmac("reports.share-link", "abc", algorithm="sha1").hexdigest()[:24]
    assert photos._signature("abc") == expected


# --- CSV exports ------------------------------------------------------------------------------


def test_net_log_csv_guards_formulas():
    """Net log text is typed by people; a spreadsheet would run "=..." as a formula."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from apps.nets import aar

    entry = SimpleNamespace(
        at=datetime(2026, 12, 24, 18, 0, tzinfo=UTC), get_kind_display=lambda: "Note",
        station_callsign="KD4SAM", to_station="", location_text="", report_id=None,
        created_by=None, text='=HYPERLINK("https://evil.example","x")',
    )  # fmt: skip
    body = aar.to_csv({"zone": "UTC", "log": [entry]})
    assert "'=HYPERLINK" in body and ",=HYPERLINK" not in body
