import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.django_db

GOOD_PASSWORD = "correct-horse-battery-staple-42"


@pytest.fixture
def env(monkeypatch):
    for name in ("USERNAME", "PASSWORD", "EMAIL"):
        monkeypatch.delenv(f"DJANGO_SUPERUSER_{name}", raising=False)

    def set_env(**values):
        for key, value in values.items():
            monkeypatch.setenv(f"DJANGO_SUPERUSER_{key.upper()}", value)

    return set_env


def superusers():
    return get_user_model().objects.filter(is_superuser=True)


def test_creates_first_superuser(env):
    env(username="admin", password=GOOD_PASSWORD, email="admin@example.org")
    call_command("bootstrap_admin")
    user = superusers().get()
    assert user.username == "admin"
    assert user.is_staff
    assert user.email == "admin@example.org"
    assert user.check_password(GOOD_PASSWORD)


def test_does_nothing_when_unset(env):
    call_command("bootstrap_admin")
    assert not superusers().exists()


def test_never_touches_existing_superuser(env):
    get_user_model().objects.create_superuser("owner", "", "original-password-123!")
    env(username="admin", password=GOOD_PASSWORD)
    call_command("bootstrap_admin")
    assert list(superusers().values_list("username", flat=True)) == ["owner"]
    assert superusers().get().check_password("original-password-123!")


def test_is_idempotent(env):
    env(username="admin", password=GOOD_PASSWORD)
    call_command("bootstrap_admin")
    env(password="a-different-password-99")
    call_command("bootstrap_admin")
    assert superusers().get().check_password(GOOD_PASSWORD)


def test_requires_both_username_and_password(env):
    env(username="admin")
    with pytest.raises(CommandError, match="both"):
        call_command("bootstrap_admin")
    assert not superusers().exists()


def test_rejects_weak_password(env):
    env(username="admin", password="password")
    with pytest.raises(CommandError, match="rejected"):
        call_command("bootstrap_admin")
    assert not superusers().exists()


def test_refuses_to_promote_existing_non_superuser(env):
    get_user_model().objects.create_user("admin", "", "some-password-123!")
    env(username="admin", password=GOOD_PASSWORD)
    with pytest.raises(CommandError, match="not a superuser"):
        call_command("bootstrap_admin")
    assert not superusers().exists()
