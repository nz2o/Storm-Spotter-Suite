"""The shared Django cache, and settings/roles read once per request (2026-12 review)."""

import pytest
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.roles import in_role
from apps.core import request_memo
from apps.core.cache_backend import TolerantRedisCache
from apps.core.models import SiteSetting


@pytest.fixture
def in_request():
    """What RequestMemoMiddleware does around a request."""
    token = request_memo._store.set({})
    yield
    request_memo._store.reset(token)


# --- the cache is shared, and never breaks a page -------------------------------------------


def test_cache_is_redis_so_every_process_shares_it():
    """A per-process cache meant a worker's result never reached the web workers."""
    import redis
    from django.conf import settings

    cache.set("shared-check", {"ok": 1}, 30)
    client = redis.Redis.from_url(settings.REDIS_URL)
    assert any(client.scan_iter("sss:dj:*shared-check"))  # in Redis, under the app's prefix
    assert cache.get("shared-check") == {"ok": 1}


def test_cache_carries_on_when_redis_is_down():
    down = TolerantRedisCache(
        "redis://127.0.0.1:1/0",
        {"OPTIONS": {"socket_connect_timeout": 0.2, "socket_timeout": 0.2}},
    )
    assert down.get("k", "fallback") == "fallback"
    assert down.get_many(["a", "b"]) == {}
    assert down.add("k", 1) is True  # "first time": go ahead
    assert down.get_or_set("k", lambda: 7) == 7
    down.set("k", 1)
    down.delete("k")
    with pytest.raises(ValueError):
        down.incr("k")


@pytest.mark.django_db
def test_sign_in_works_with_the_cache_down(monkeypatch, django_user_model):
    """allauth's rate limits use the cache; with Redis down, signing in still works."""
    from django.core.cache import caches

    caches["default"]  # noqa: B018  (make the connection, so it can be swapped)
    down = TolerantRedisCache(
        "redis://127.0.0.1:1/0",
        {"OPTIONS": {"socket_connect_timeout": 0.2, "socket_timeout": 0.2}},
    )
    monkeypatch.setattr(caches._connections, "default", down)
    user = django_user_model.objects.create_user("down", "d@example.org", "pw-Abcdef-123")
    response = Client().post("/accounts/login/", {"login": user.email, "password": "pw-Abcdef-123"})
    assert response.status_code == 302


# --- site settings: asked once per request, a change seen at once ---------------------------


@pytest.mark.django_db
def test_setting_read_once_per_request(in_request):
    SiteSetting.objects.create(key="memo.test", value={"a": 1})
    with CaptureQueriesContext(connection) as queries:
        for _ in range(5):
            assert SiteSetting.read("memo.test").value == {"a": 1}
    assert len(queries) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["update_or_create", "save", "delete", "queryset_delete"])
def test_setting_change_is_seen_in_the_same_request(in_request, change):
    row = SiteSetting.objects.create(key="memo.test", value={"a": 1})
    assert SiteSetting.read("memo.test").value == {"a": 1}
    if change == "update_or_create":
        SiteSetting.objects.update_or_create(key="memo.test", defaults={"value": {"a": 2}})
    elif change == "save":
        row.value = {"a": 2}
        row.save()
    elif change == "delete":
        row.delete()
    else:
        SiteSetting.objects.filter(key="memo.test").delete()
    again = SiteSetting.read("memo.test")
    assert (again.value if again else None) == (None if "delete" in change else {"a": 2})


@pytest.mark.django_db
def test_changing_a_copy_never_changes_what_others_read(in_request):
    SiteSetting.objects.create(key="memo.test", value={"list": [1]})
    SiteSetting.read("memo.test").value["list"].append(2)
    assert SiteSetting.read("memo.test").value == {"list": [1]}


@pytest.mark.django_db
def test_outside_a_request_settings_are_always_fresh():
    """Celery tasks and listeners: no store, every read goes to the database."""
    SiteSetting.objects.create(key="memo.test", value=1)
    SiteSetting.objects.filter(key="memo.test").update(value=2)  # no signal at all
    assert SiteSetting.read("memo.test").value == 2


# --- roles ------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_roles_read_once_per_request(in_request, django_user_model):
    user = django_user_model.objects.create_user("r", "r@example.org", "pw-Abcdef-123")
    user.groups.add(Group.objects.get_or_create(name="moderator")[0])
    with CaptureQueriesContext(connection) as queries:
        for _ in range(5):
            assert in_role(user, "moderator") and not in_role(user, "administrator")
    assert len(queries) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("how", ["user_side", "group_side", "clear", "set"])
def test_role_change_is_seen_in_the_same_request(in_request, django_user_model, how):
    user = django_user_model.objects.create_user("r", "r@example.org", "pw-Abcdef-123")
    group, _ = Group.objects.get_or_create(name="moderator")
    assert not in_role(user, "moderator")
    if how == "user_side":
        user.groups.add(group)
    elif how == "group_side":
        group.user_set.add(user)
    elif how == "set":
        user.groups.set([group])
    else:
        user.groups.add(group)
        assert in_role(user, "moderator")
        user.groups.clear()
        assert not in_role(user, "moderator")
        return
    assert in_role(user, "moderator")


def test_anonymous_has_no_roles():
    from django.contrib.auth.models import AnonymousUser

    assert not in_role(AnonymousUser(), "administrator") and not in_role(None, "x")


# --- the pages that asked most --------------------------------------------------------------


@pytest.mark.django_db
def test_home_page_asks_for_each_setting_once(django_user_model):
    user = django_user_model.objects.create_user("h", "h@example.org", "pw-Abcdef-123")
    client = Client()
    client.force_login(user)
    client.get("/")  # warm-up (sessions, policy gate)
    with CaptureQueriesContext(connection) as queries:
        assert client.get("/").status_code == 200
    settings_reads = [q["sql"] for q in queries if 'FROM "core_site_setting"' in q["sql"]]
    group_reads = [q["sql"] for q in queries if 'FROM "auth_group"' in q["sql"]]
    assert len(settings_reads) == len(set(settings_reads))  # no setting asked twice
    assert len(group_reads) <= 1
