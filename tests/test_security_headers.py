"""Content-Security-Policy (report-only by default), its report endpoint, and HSTS."""

import json
import logging
import re

import pytest
from django.test import Client, override_settings

PASSWORD = "pw-Abcdef-123"


def _nonce(response):
    header = response.headers.get("Content-Security-Policy-Report-Only", "")
    found = re.search(r"'nonce-([^']+)'", header)
    return found.group(1) if found else None


@pytest.fixture
def staff(django_user_model):
    return django_user_model.objects.create_superuser("boss", "b@example.org", PASSWORD)


@pytest.mark.django_db
def test_report_only_policy_by_default(client):
    response = client.get("/")
    assert "Content-Security-Policy" not in response.headers  # nothing is blocked yet
    policy = response.headers["Content-Security-Policy-Report-Only"]
    for part in ("default-src 'self'", "object-src 'none'", "frame-ancestors 'none'",
                 "report-uri /csp-report/", "img-src 'self' data: blob: https:"):  # fmt: skip
        assert part in policy


@pytest.mark.django_db
@pytest.mark.parametrize("user", [False, True])
def test_inline_scripts_on_public_pages_carry_the_nonce(django_user_model, user):
    client = Client()
    if user:
        client.force_login(django_user_model.objects.create_user("m", "m@example.org", PASSWORD))
    response = client.get("/")
    nonce = _nonce(response)
    body = response.content.decode()
    inline = re.findall(r"<script(?![^>]*\bsrc=)(?![^>]*type=\"application/json\")([^>]*)>", body)
    assert nonce and inline and all(f'nonce="{nonce}"' in attrs for attrs in inline)


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="spotter.urls_admin", SERVICE_ROLE="admin")
@pytest.mark.parametrize("path", ["/config/streams/", "/config/map/", "/config/photos/"])
def test_inline_scripts_on_config_pages_carry_the_nonce(staff, path):
    client = Client()
    client.force_login(staff)
    response = client.get(path)
    assert response.status_code == 200
    nonce = _nonce(response)
    body = response.content.decode()
    inline = re.findall(r"<script(?![^>]*\bsrc=)(?![^>]*type=\"application/json\")([^>]*)>", body)
    assert all(f'nonce="{nonce}"' in attrs for attrs in inline)


@pytest.mark.django_db
@pytest.mark.parametrize("mode,enforce,report", [("enforce", True, False), ("off", False, False)])
def test_modes(settings, client, mode, enforce, report):
    policy = settings.SECURE_CSP_REPORT_ONLY or settings.SECURE_CSP
    settings.SECURE_CSP = policy if enforce else {}
    settings.SECURE_CSP_REPORT_ONLY = policy if report else {}
    response = client.get("/")
    assert ("Content-Security-Policy" in response.headers) is enforce
    assert ("Content-Security-Policy-Report-Only" in response.headers) is report


# --- the report endpoint ----------------------------------------------------------------------


def _report(**fields):
    body = {
        "document-uri": "https://site.example/net/3/?x=1",
        "effective-directive": "script-src-elem",
        "blocked-uri": "inline",
        "source-file": "https://site.example/net/3/",
        "line-number": 40,
        **fields,
    }
    return json.dumps({"csp-report": body})


@pytest.mark.django_db
def test_reports_are_logged_once(client, caplog):
    caplog.set_level(logging.WARNING, logger="apps.core.csp")
    for _ in range(3):
        response = client.post("/csp-report/", _report(), content_type="application/csp-report")
        assert response.status_code == 204
    client.post(
        "/csp-report/", _report(**{"line-number": 41}), content_type="application/csp-report"
    )
    lines = [r.getMessage() for r in caplog.records if r.name == "apps.core.csp"]
    assert len(lines) == 2  # the same thing three times is one line; another line is another
    assert "script-src-elem" in lines[0] and "/net/3/" in lines[0] and "x=1" not in lines[0]


@pytest.mark.django_db
def test_reporting_api_format_and_junk(client, caplog):
    caplog.set_level(logging.WARNING, logger="apps.core.csp")
    modern = [{"type": "csp-violation", "body": {"documentURL": "https://s.example/",
               "effectiveDirective": "script-src-attr", "blockedURL": "inline"}}]  # fmt: skip
    assert client.post("/csp-report/", json.dumps(modern),
                       content_type="application/reports+json").status_code == 204  # fmt: skip
    assert client.post("/csp-report/", "not json", content_type="text/plain").status_code == 400
    assert client.post("/csp-report/", "x" * 20000, content_type="text/plain").status_code == 413
    assert client.get("/csp-report/").status_code == 405
    assert any("script-src-attr" in r.getMessage() for r in caplog.records)


# --- HSTS -------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_hsts_off_unless_set(settings, client):
    assert settings.SECURE_HSTS_SECONDS == 0
    assert "Strict-Transport-Security" not in client.get("/", secure=True).headers
    settings.SECURE_HSTS_SECONDS = 3600  # read when the middleware loads: a new client
    response = Client().get("/", secure=True)
    assert response.headers["Strict-Transport-Security"] == "max-age=3600"


SRC = __import__("pathlib").Path(__file__).resolve().parent.parent / "src"


def test_no_inline_event_handlers_or_eval_in_templates():
    """on…= attributes and htmx trigger filters ([…] runs through eval) are refused by an
    enforced CSP; static/js/actions.js covers them with data attributes."""
    handler = re.compile(r"<[^>]*\son[a-z]+\s*=", re.S)
    trigger_filter = re.compile(r'hx-trigger="[^"]*\[')
    found = []
    for path in SRC.rglob("*.html"):
        text = path.read_text()
        if handler.search(text) or trigger_filter.search(text) or "javascript:" in text:
            found.append(str(path.relative_to(SRC)))
    assert found == []


@pytest.mark.django_db
def test_base_page_loads_the_actions_script(client):
    assert b"js/actions.js" in client.get("/").content


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="spotter.urls_admin", SERVICE_ROLE="admin")
def test_confirm_text_is_html_escaped_not_js_escaped(staff):
    """Was escapejs inside onclick; as a data attribute it takes ordinary HTML escaping."""
    from apps.nets.models import Organization

    Organization.objects.create(name="O'Brien <b>ARES</b>")
    client = Client()
    client.force_login(staff)
    html = client.get("/config/districts/").content.decode()
    assert 'data-ask="Remove O&#x27;Brien &lt;b&gt;ARES&lt;/b&gt;?"' in html
    assert "\\u0027" not in html


@pytest.mark.django_db
def test_head_has_headers_but_no_body(client):
    get = client.get("/")
    head = client.head("/")
    assert head.status_code == 200
    assert head.content == b""
    assert head["Content-Length"] == str(len(get.content))
    assert head["Content-Type"] == get["Content-Type"]


def test_head_middleware_drops_the_body_itself():
    """The test client strips HEAD bodies on its own, so call the middleware directly."""
    from django.http import HttpResponse, StreamingHttpResponse
    from django.test import RequestFactory

    from apps.core.middleware import HeadWithoutBodyMiddleware

    rf = RequestFactory()
    plain = HeadWithoutBodyMiddleware(lambda r: HttpResponse(b"hello"))
    head = plain(rf.head("/"))
    assert head.content == b"" and head["Content-Length"] == "5"
    assert plain(rf.get("/")).content == b"hello"
    stream = HeadWithoutBodyMiddleware(lambda r: StreamingHttpResponse(iter([b"a", b"b"])))
    assert b"".join(stream(rf.head("/")).streaming_content) == b""
