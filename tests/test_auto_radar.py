"""Automatic radar site and the profile's Home radar (owner request 2026-12-24)."""

from datetime import timedelta

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.test import Client
from django.utils import timezone

from apps.accounts.models import SavedPlace, UserOffice, UserPhone, UserPresence
from apps.alerts import auto_radar, radar
from apps.alerts.models import Office

from .test_accounts import _profile_post, make_user

pytestmark = pytest.mark.django_db

SITES = [
    {"id": "BMX", "name": "Birmingham", "lat": 33.17, "lon": -86.77},
    {"id": "HTX", "name": "Huntsville", "lat": 34.93, "lon": -86.08},
    {"id": "MXX", "name": "Maxwell AFB", "lat": 32.54, "lon": -85.79},
    {"id": "FFC", "name": "Atlanta", "lat": 33.36, "lon": -84.57},
    {"id": "OHX", "name": "Nashville", "lat": 36.25, "lon": -86.56},
]


def box(x, y, size=0.4):
    return MultiPolygon(
        Polygon(((x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y))), srid=4326
    )


@pytest.fixture(autouse=True)
def sites(monkeypatch):
    monkeypatch.setattr(radar, "radar_sites", lambda: SITES)
    monkeypatch.setattr(radar, "_builtin_sites", lambda: SITES)


@pytest.fixture
def site_cwa():
    # The site's primary CWA, around Atlanta.
    return Office.objects.create(
        code="FFC", name="Peachtree City", states=["GA"], boundary=box(-84.8, 33.2),
        is_selected=True, is_primary=True,
    )  # fmt: skip


def ids(found):
    return [(c.site, c.why) for c in found]


def present(user, lon, lat, minutes_ago=5, source="", tracking=True):
    return UserPresence.objects.create(
        user=user, location=Point(lon, lat, srid=4326), source=source, tracking=tracking,
        located_at=timezone.now() - timedelta(minutes=minutes_ago),
    )  # fmt: skip


def test_signed_out_gets_the_site_cwa(site_cwa):
    from django.contrib.auth.models import AnonymousUser

    assert ids(auto_radar.candidates(AnonymousUser())) == [
        ("FFC", "nearest the middle of this site's CWA (FFC)")
    ]


def test_nothing_to_go_on():
    from django.contrib.auth.models import AnonymousUser

    assert auto_radar.candidates(AnonymousUser()) == []
    assert auto_radar.candidates(make_user()) == []


def test_full_chain_in_order(site_cwa):
    user = make_user()
    present(user, -86.6, 34.8)  # near Huntsville, live tracking
    SavedPlace.objects.create(user=user, kind="home", location=Point(-86.8, 33.5, srid=4326))
    hun = Office.objects.create(
        code="OHX", name="Nashville", states=["TN"], boundary=box(-86.8, 36.0)
    )
    UserOffice.objects.create(user=user, office=hun, is_primary=True)
    assert ids(auto_radar.candidates(user)) == [
        ("HTX", "nearest your location"),
        ("BMX", "nearest your Home place"),
        ("OHX", "nearest the middle of your primary CWA (OHX)"),
        ("FFC", "nearest the middle of this site's CWA (FFC)"),
    ]


def test_same_radar_twice_is_listed_once(site_cwa):
    user = make_user()
    SavedPlace.objects.create(user=user, kind="home", location=Point(-84.5, 33.4, srid=4326))
    assert ids(auto_radar.candidates(user)) == [("FFC", "nearest your Home place")]


def test_aprs_position_counts_within_the_window(site_cwa):
    user = make_user()
    presence = present(user, -86.6, 34.8, minutes_ago=150, source="aprs", tracking=False)
    assert auto_radar.candidates(user)[0].why == "nearest your APRS position"  # 2.5 h < 3 h
    presence.located_at = timezone.now() - timedelta(hours=3, minutes=5)
    presence.save()
    assert auto_radar.candidates(user)[0].site == "FFC"  # too old: next step
    auto_radar.save(position_hours=4)
    assert auto_radar.candidates(user)[0].why == "nearest your APRS position"
    auto_radar.save(position_hours=2)
    assert auto_radar.get() == {"position_hours": 2}
    auto_radar.save(position_hours=9)  # not a choice
    assert auto_radar.get() == {"position_hours": 3}


def test_device_position_needs_live_tracking(site_cwa):
    user = make_user()
    present(user, -86.6, 34.8, tracking=False)  # an old device fix, tracking stopped
    assert auto_radar.candidates(user)[0].site == "FFC"


def test_zip_code_when_no_home_place(site_cwa):
    user = make_user()
    user.zip_location = Point(-85.9, 32.6, srid=4326)
    user.save()
    assert ids(auto_radar.candidates(user))[0] == ("MXX", "nearest your ZIP code")


def test_home_radar_overrides_everything(site_cwa):
    user = make_user(home_radar="OHX")
    present(user, -86.6, 34.8)
    assert ids(auto_radar.candidates(user)) == [("OHX", "your Home radar")]
    assert auto_radar.candidates(user)[0].home
    user.home_radar = "ZZZ"  # no longer a NEXRAD site: automatic again
    assert auto_radar.candidates(user)[0].site == "HTX"


def test_nearest_site_accounts_for_latitude(monkeypatch):
    # 1° of longitude at 60° N is half a degree of latitude: the east one is nearer.
    monkeypatch.setattr(radar, "radar_sites", lambda: [
        {"id": "AAA", "name": "North", "lat": 60.8, "lon": -150.0},
        {"id": "BBB", "name": "East", "lat": 60.0, "lon": -148.8},
    ])  # fmt: skip
    assert radar.nearest_site(Point(-150.0, 60.0, srid=4326))["id"] == "BBB"


# --- /map/radar/?site=auto ------------------------------------------------------------------


@pytest.fixture
def fake_radar(monkeypatch):
    """map_radar stand-in: sites in `down` have nothing current."""
    down = set()

    def fake(product, site=None, now=None, source="auto", palette=None):
        if site in down:
            return {"error": f"No current reflectivity from K{site} from any source just now."}
        return {"kind": "tiles", "url": f"https://tiles.example/{site}/{{z}}/{{x}}/{{y}}.png",
                "caption": f"K{site} reflectivity"}  # fmt: skip

    monkeypatch.setattr(radar, "map_radar", fake)
    return down


def test_auto_endpoint_picks_and_is_private(client, site_cwa, fake_radar):
    user = make_user()
    present(user, -86.6, 34.8)
    client.force_login(user)
    response = client.get("/map/radar/?product=N0B&site=auto")
    body = response.json()
    assert (body["site"], body["autoWhy"], body["autoHome"]) == (
        "HTX",
        "nearest your location",
        False,
    )
    assert response["Cache-Control"] == "private, no-cache"
    # The mosaic has no site: unchanged, and shareable.
    mosaic = client.get("/map/radar/?product=mosaic&site=auto")
    assert "site" not in mosaic.json() and mosaic["Cache-Control"].startswith("public")


def test_auto_endpoint_passes_over_a_radar_with_nothing(client, site_cwa, fake_radar):
    user = make_user()
    present(user, -86.6, 34.8)
    client.force_login(user)
    fake_radar.add("HTX")
    body = client.get("/map/radar/?product=N0B&site=auto").json()
    assert body["site"] == "FFC"
    assert (
        body["autoWhy"] == "nearest the middle of this site's CWA (FFC); KHTX has nothing current"
    )


def test_home_radar_down_has_no_fallback(client, site_cwa, fake_radar):
    client.force_login(make_user(home_radar="OHX"))
    fake_radar.add("OHX")
    body = client.get("/map/radar/?product=N0B&site=auto").json()
    assert body["site"] == "OHX" and "error" in body and body["autoHome"]
    assert "Home radar is set in your profile" in body["error"]


def test_auto_endpoint_with_nothing_to_go_on(client, fake_radar):
    assert Client().get("/map/radar/?product=N0B&site=auto").json() == {"autoNone": True}


def test_playback_resolves_auto(client, site_cwa, monkeypatch):
    from apps.core import playback

    seen = {}

    def frames(product, site, start, end, cfg=None):
        seen["site"] = site
        return {"frames": []}

    monkeypatch.setattr(playback, "radar_frames", frames)
    client.force_login(make_user())
    end = timezone.now()
    start = end - timedelta(hours=1)
    client.get("/map/playback/", {"start": start.isoformat(), "end": end.isoformat(),
                                  "product": "N0B", "site": "auto"})  # fmt: skip
    assert seen.get("site") == "FFC"


# --- profile and Config ---------------------------------------------------------------------


def test_profile_home_radar(client):
    Office.objects.create(code="BMX", name="Birmingham", states=["AL"])
    user = make_user()
    client.force_login(user)
    page = client.get("/accounts/profile/").content.decode()
    assert "Home radar" in page and "overrides the automatic choice" in page
    assert '<option value="BMX">KBMX · Birmingham</option>' in page
    post = _profile_post(**{"o-offices": ["BMX"], "p-home_radar": "OHX"})
    assert client.post("/accounts/profile/", post).status_code == 302
    user.refresh_from_db()
    assert user.home_radar == "OHX"
    post["p-home_radar"] = ""  # back to automatic
    UserPhone.objects.filter(user=user).delete()  # the post adds it again
    assert client.post("/accounts/profile/", post).status_code == 302
    user.refresh_from_db()
    assert user.home_radar == ""
    post["p-home_radar"] = "ZZZ"  # not a NEXRAD site
    UserPhone.objects.filter(user=user).delete()
    assert client.post("/accounts/profile/", post).status_code == 200
    user.refresh_from_db()
    assert user.home_radar == ""


@pytest.mark.urls("spotter.urls_admin")
def test_config_setting(admin_client):
    page = admin_client.get("/config/map/").content.decode()
    assert 'id="auto-radar"' in page
    response = admin_client.post("/config/map/auto-radar/", {"position_hours": "4"})
    assert response.status_code == 302
    assert auto_radar.get()["position_hours"] == 4
