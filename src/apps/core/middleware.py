"""Allow plain-HTTP sessions from local networks while keeping HTTPS-only cookies elsewhere.

With DJANGO_BEHIND_TLS_PROXY=true, every cookie the app sets is marked Secure (HTTPS-only),
so logging in over plain HTTP (e.g. http://<host>:<port> on the LAN, bypassing the reverse
proxy) silently fails. When DJANGO_ALLOW_HTTP_FROM_LOCAL=true, this middleware drops the
Secure flag for responses to plain-HTTP requests whose client address is in
DJANGO_LOCAL_NETWORKS. HTTPS requests, and HTTP requests from anywhere else, are untouched.

Traffic on those local HTTP sessions is unencrypted. Intended for trusted dev/lab networks,
not production.
"""

from ipaddress import ip_address, ip_network

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.middleware.csrf import CsrfViewMiddleware
from django.middleware.security import SecurityMiddleware


class LocalHttpCookieMiddleware:
    """Reads ALLOW_HTTP_FROM_LOCAL and LOCAL_NETWORKS per request, so a change in Config →
    Site settings applies without a restart (apps.core.conf)."""

    def __init__(self, get_response):
        self.get_response = get_response
        self._parsed = (None, [])

    @property
    def networks(self):
        current = tuple(settings.LOCAL_NETWORKS)
        if self._parsed[0] != current:
            try:
                nets = [ip_network(n, strict=False) for n in current]
            except ValueError as exc:
                raise ImproperlyConfigured(f"Invalid DJANGO_LOCAL_NETWORKS entry: {exc}") from exc
            self._parsed = (current, nets)
        return self._parsed[1]

    def __call__(self, request):
        response = self.get_response(request)
        if not settings.ALLOW_HTTP_FROM_LOCAL:
            return response
        if not request.is_secure() and self.is_local(request.META.get("REMOTE_ADDR", "")):
            for morsel in response.cookies.values():
                morsel["secure"] = False
        return response

    def is_local(self, addr):
        try:
            ip = ip_address(addr)
        except ValueError:
            return False
        if ip.version == 6 and ip.ipv4_mapped:  # e.g. ::ffff:10.0.1.5
            ip = ip.ipv4_mapped
        return any(ip in net for net in self.networks)


class SiteSettingsMiddleware:
    """Applies Config → Site settings changes made by any process (apps.core.conf): a Redis
    version check at most every couple of seconds, a database read only when it changed."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from . import conf

        conf.load()
        return self.get_response(request)


class LiveSecurityMiddleware(SecurityMiddleware):
    """Django's SecurityMiddleware reads HSTS once at startup; this reads it per response,
    so the Config setting applies at once."""

    def process_response(self, request, response):
        self.sts_seconds = settings.SECURE_HSTS_SECONDS
        self.sts_include_subdomains = settings.SECURE_HSTS_INCLUDE_SUBDOMAINS
        return super().process_response(request, response)


class LiveCsrfViewMiddleware(CsrfViewMiddleware):
    """Django's CSRF middleware works out the trusted origins once; this redoes it when
    CSRF_TRUSTED_ORIGINS changes (Config → Site settings)."""

    _CACHED = ("csrf_trusted_origins_hosts", "allowed_origins_exact", "allowed_origin_subdomains")

    def process_view(self, request, callback, callback_args, callback_kwargs):
        current = tuple(settings.CSRF_TRUSTED_ORIGINS)
        if getattr(self, "_origins_for", None) != current:
            for name in self._CACHED:
                self.__dict__.pop(name, None)
            self._origins_for = current
        return super().process_view(request, callback, callback_args, callback_kwargs)


class UserTimeZoneMiddleware:
    """Show times in local time (owner decisions 2026-12-02/03: not Z): the zone on the
    person's profile, else the site's default zone (Config → Reports), for signed-out
    visitors too. Stored times are UTC either way; this only changes what is displayed."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from zoneinfo import ZoneInfo

        from django.utils import timezone

        from apps.reports.config import user_time_zone

        user = getattr(request, "user", None)
        try:
            zone = user_time_zone(user if user is not None and user.is_authenticated else None)
            timezone.activate(ZoneInfo(zone))
        except Exception:  # noqa: BLE001  a broken setting must not take pages down
            timezone.deactivate()
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()


class HeadWithoutBodyMiddleware:
    """Answer HEAD with the headers GET would send and no body (RFC 9110).

    Django's views render a body for HEAD as for GET. Gunicorn drops it, but logs a warning
    each time, so uptime checks that use HEAD filled the error log. Outermost in MIDDLEWARE,
    so Content-Length is still the GET body's length.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.method != "HEAD":
            return response
        if response.streaming:
            response.streaming_content = iter(())
        else:
            if not response.has_header("Content-Length"):
                response["Content-Length"] = str(len(response.content))
            response.content = b""
        return response


class SetupGateMiddleware:
    """Until first-time setup is finished (apps.core.setup): the admin site sends everything
    to the wizard (but Config, for the wizard's own signed-in session), and the public site
    shows "Setup in progress". Health checks, static files and CSP reports always pass."""

    ALWAYS = ("/healthz", "/static/", "/favicon.ico", "/csp-report/", "/media/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from . import setup

        path = request.path
        if path.startswith(self.ALWAYS) or setup.is_complete():
            return self.get_response(request)
        if settings.SERVICE_ROLE == "admin":
            if path.startswith("/setup/"):
                return self.get_response(request)
            if path.startswith(("/config/", "/accounts/")):
                from .setup_views import in_wizard_session

                # The guide's links: only the wizard's own session, signed in as the
                # administrator it made.
                if in_wizard_session(request):
                    return self.get_response(request)
            from django.shortcuts import redirect

            return redirect("/setup/")
        from .setup_views import pending_page

        return pending_page(request)


class SetupReturnMiddleware:
    """A Config form shown inside the setup wizard (apps.core.setup_embed) posts with a
    ``_wizard`` field naming its step: after the save, back to that step instead of the
    Config page. When the form has a problem, Config's page shows it, with a way back."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            settings.SERVICE_ROLE != "admin"
            or request.method != "POST"
            or not request.path.startswith("/config/")
            or request.headers.get("HX-Request")
        ):
            return response
        from . import setup_embed, setup_guide

        step = request.POST.get(setup_embed.FIELD, "")
        if step not in setup_guide.BY_SLUG:
            return response
        back = f"/setup/{step}/"
        if response.status_code in (301, 302, 303) and response.get("Location", "").startswith(
            "/config/"
        ):
            fragment = response["Location"].partition("#")[2]
            response["Location"] = back + (f"#{fragment}" if fragment else "")
        elif response.status_code in (200, 400) and "text/html" in response.get("Content-Type", ""):
            note = (
                '<p class="result err">Setup wizard: fix the problem below and save again, or '
                f'<a href="{back}">go back to the wizard</a>.</p>'
            )
            body = response.content.decode()
            marker = "<!--sss:content-->"
            if marker in body:
                response.content = body.replace(marker, marker + note, 1).encode()
        return response
