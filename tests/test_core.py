import pytest
from django.test import override_settings

pytestmark = pytest.mark.django_db


def test_healthz_ok(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "status": "ok",
        "service": "public",
        "database": "ok",
        "redis": "ok",
        "partitions": "ok",
    }
    assert "no-cache" in response["Cache-Control"]


def test_healthz_reports_unreachable_redis(client, settings):
    settings.REDIS_URL = "redis://127.0.0.1:1/0"
    response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json()["redis"] == "error"


def test_home_renders_layout_shell(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"ops-grid" in response.content


def test_public_service_does_not_mount_admin(client):
    """FR-111: admin routes must not exist on the public service at all."""
    assert client.get("/admin/").status_code == 404
    assert client.get("/login/").status_code == 404


@override_settings(ROOT_URLCONF="spotter.urls_admin", SERVICE_ROLE="admin")
def test_admin_service_mounts_admin_and_healthz(client):
    response = client.get("/")
    assert response.status_code == 302
    assert "/login/" in response["Location"]
    assert client.get("/healthz").json()["service"] == "admin"


@override_settings(ROOT_URLCONF="spotter.urls_admin", SERVICE_ROLE="admin")
def test_admin_view_site_links_to_public_app(admin_client, settings):
    response = admin_client.get("/")
    assert response.status_code == 200
    assert f'href="{settings.PUBLIC_BASE_URL}/"' in response.content.decode()


def test_healthz_reports_missing_partitions(client):
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYYMM')")
        month = cursor.fetchone()[0]
        cursor.execute(f"ALTER TABLE slack_post DETACH PARTITION slack_post_p{month}")
    response = client.get("/healthz")
    assert response.status_code == 503
    assert f"slack_post_p{month}" in response.json()["partitions"]
