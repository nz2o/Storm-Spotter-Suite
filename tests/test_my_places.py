"""Home and Work on a person's own map (owner request 2026-12-04; start of FR-90/91)."""

import json

import pytest

from apps.accounts import places
from apps.accounts.models import SavedPlace

from .test_nets import person
from .test_reports import spotter  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def map_config(client, path="/"):
    body = client.get(path).content.decode()
    start = body.index('id="map-config"')
    start = body.index(">", start) + 1
    return json.loads(body[start : body.index("</script>", start)])


def test_set_move_and_clear(client, spotter):  # noqa: F811
    client.force_login(spotter)
    page = client.get("/places/home-work/").content.decode()
    assert "My places on the map" in page and "Only you see them" in page
    r = client.post(
        "/accounts/places/",
        {"home_lat": "33.4", "home_lon": "-86.8", "home_address": "123 Main St, Pelham AL"},
    )
    assert r.status_code == 302 and r["Location"].endswith("/places/home-work/")
    home = SavedPlace.objects.get(user=spotter, kind="home")
    assert (home.location.y, home.location.x, home.address) == (
        33.4,
        -86.8,
        "123 Main St, Pelham AL",
    )
    client.post("/accounts/places/", {"home_lat": "33.5", "home_lon": "-86.7"})
    assert SavedPlace.objects.get(user=spotter, kind="home").location.y == 33.5
    client.post("/accounts/places/", {"work_lat": "95", "work_lon": "0"})  # off the map
    assert not SavedPlace.objects.filter(kind="work").exists()
    client.post("/accounts/places/", {"home_clear": "1"})
    assert not SavedPlace.objects.filter(user=spotter).exists()


def test_only_the_owner_sees_them(client, spotter):  # noqa: F811
    places.save(spotter, "home", 33.4, -86.8, "123 Main St")
    places.save(spotter, "work", 33.5, -86.8)
    client.force_login(spotter)
    cfg = map_config(client)
    kinds = sorted(f["properties"]["kind"] for f in cfg["myPlaces"]["features"])
    assert kinds == ["home", "work"]
    assert "123 Main St" not in client.get("/map/data/").content.decode()
    other = person("other", "KD4OTH")
    client.force_login(other)
    assert map_config(client)["myPlaces"]["features"] == []
    client.logout()
    assert "myPlaces" not in map_config(client)


def test_lookup_is_not_cached(client, spotter, monkeypatch):  # noqa: F811
    from apps.reports import geocode

    calls = []

    def fake(queries, remember=True):
        calls.append((queries, remember))
        return (33.41, -86.79, "census")

    monkeypatch.setattr(geocode, "lookup", fake)
    client.force_login(spotter)
    r = client.get("/accounts/places/lookup/", {"q": "123 Main St, Pelham AL"})
    assert r.json() == {"ok": True, "lat": 33.41, "lon": -86.79}
    assert calls == [(["123 Main St, Pelham AL"], False)]
    assert client.get("/accounts/places/lookup/", {"q": "x"}).status_code == 400
    client.logout()
    assert client.get("/accounts/places/lookup/", {"q": "123 Main"}).status_code == 302


def test_removed_account_loses_its_places(spotter, admin_user):  # noqa: F811
    from apps.accounts import removal

    places.save(spotter, "home", 33.4, -86.8)
    removal._sign_in_data(spotter)
    assert not SavedPlace.objects.exists()
