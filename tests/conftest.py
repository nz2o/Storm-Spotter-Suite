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


@pytest.fixture(autouse=True)
def no_live_nws_hazard_links(request, monkeypatch):
    """Relay looks up an NWS hazard-page link, radar and city temperatures over the network;
    keep tests offline by default.
    Tests that exercise the lookup itself mark themselves with @pytest.mark.live_links."""
    if request.node.get_closest_marker("live_links"):
        return
    from apps.slack import relay

    monkeypatch.setattr(relay, "_nws_hazards_url", lambda alert: None)
    monkeypatch.setattr(relay, "_radar_layer", lambda alert, storm_based: None)
    monkeypatch.setattr(relay, "_city_temperatures", lambda alert, version: [])
