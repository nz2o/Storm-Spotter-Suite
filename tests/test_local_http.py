"""LocalHttpCookieMiddleware: plain HTTP from local networks gets non-Secure cookies."""

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

pytestmark = [pytest.mark.django_db, pytest.mark.urls("spotter.urls_admin")]

LOCAL = "10.0.1.50"
OUTSIDE = "203.0.113.7"  # TEST-NET-3


@pytest.fixture
def behind_proxy(settings):
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    settings.SESSION_COOKIE_SECURE = True
    settings.CSRF_COOKIE_SECURE = True
    settings.ALLOW_HTTP_FROM_LOCAL = True
    return settings


def csrf_cookie(response, settings):
    # The sign-in page renders a form with {% csrf_token %}, which sets the CSRF cookie.
    return response.cookies[settings.CSRF_COOKIE_NAME]


def get_login(remote_addr, **extra):
    return Client().get("/accounts/login/", REMOTE_ADDR=remote_addr, **extra)


def test_local_http_gets_non_secure_cookie(behind_proxy):
    assert not csrf_cookie(get_login(LOCAL), behind_proxy)["secure"]


def test_ipv4_mapped_ipv6_local_address_counts_as_local(behind_proxy):
    assert not csrf_cookie(get_login(f"::ffff:{LOCAL}"), behind_proxy)["secure"]


def test_outside_http_keeps_secure_cookie(behind_proxy):
    assert csrf_cookie(get_login(OUTSIDE), behind_proxy)["secure"]


def test_local_https_keeps_secure_cookie(behind_proxy):
    response = get_login(LOCAL, HTTP_X_FORWARDED_PROTO="https")
    assert csrf_cookie(response, behind_proxy)["secure"]


def test_custom_network_list_is_respected(behind_proxy):
    behind_proxy.LOCAL_NETWORKS = ["10.0.1.0/24"]
    assert not csrf_cookie(get_login("10.0.1.9"), behind_proxy)["secure"]
    assert csrf_cookie(get_login("10.0.2.9"), behind_proxy)["secure"]


def test_disabled_by_default_keeps_secure_cookie(behind_proxy):
    behind_proxy.ALLOW_HTTP_FROM_LOCAL = False
    assert csrf_cookie(get_login(LOCAL), behind_proxy)["secure"]


def test_invalid_network_is_a_configuration_error(behind_proxy):
    behind_proxy.LOCAL_NETWORKS = ["not-a-network"]
    with pytest.raises(ImproperlyConfigured):
        get_login(LOCAL)
