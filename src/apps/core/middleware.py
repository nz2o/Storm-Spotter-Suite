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
from django.core.exceptions import ImproperlyConfigured, MiddlewareNotUsed


class LocalHttpCookieMiddleware:
    def __init__(self, get_response):
        if not settings.ALLOW_HTTP_FROM_LOCAL:
            raise MiddlewareNotUsed
        self.get_response = get_response
        try:
            self.networks = [ip_network(n, strict=False) for n in settings.LOCAL_NETWORKS]
        except ValueError as exc:
            raise ImproperlyConfigured(f"Invalid DJANGO_LOCAL_NETWORKS entry: {exc}") from exc

    def __call__(self, request):
        response = self.get_response(request)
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


class UserTimeZoneMiddleware:
    """Show times in the time zone on the person's profile (owner decision 2026-12-02).
    With none set (or signed out), times stay in UTC, marked Z. Stored times are UTC
    either way; this only changes what templates display."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from zoneinfo import ZoneInfo

        from django.utils import timezone

        from apps.core import timezones

        user = getattr(request, "user", None)
        zone = getattr(user, "time_zone", "") if user is not None and user.is_authenticated else ""
        if zone and timezones.valid(zone):
            timezone.activate(ZoneInfo(zone))
        else:
            timezone.deactivate()
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
