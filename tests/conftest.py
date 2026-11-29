import json
from pathlib import Path

import pytest
import redis
from django.conf import settings

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    """Create monthly partitions in the test database, as every deploy does."""
    from apps.core.partitions import ensure_monthly_partitions

    with django_db_blocker.unblock():
        ensure_monthly_partitions()


@pytest.fixture(autouse=True)
def clean_status_store():
    """Tests share Redis; drop this app's keys (status, ETags, locks) around each test."""
    client = redis.Redis.from_url(settings.REDIS_URL)
    for key in client.scan_iter("sss:*"):
        client.delete(key)
    yield
    for key in client.scan_iter("sss:*"):
        client.delete(key)


def load_fixture(name):
    path = FIXTURES / name
    return (
        json.loads(path.read_text()) if path.suffix in (".json", ".geojson") else path.read_text()
    )
