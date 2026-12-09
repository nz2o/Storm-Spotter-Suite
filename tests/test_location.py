"""Your location on the map (FR-85/86/87; owner decisions 2026-12-07): ZIP centres, status,
and positions shared with net control only while checked in and moving."""

import io
import json
import zipfile
from datetime import timedelta

import pytest
from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.accounts import presence
from apps.accounts.models import LocationFix, UserPresence
from apps.core import zipcodes
from apps.core.models import ZipCentroid
from apps.nets import service
from apps.nets.models import Station

from .test_nets import office, person, warning  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def gazetteer(rows):
    text = "GEOID\tALAND\tAWATER\tALAND_SQMI\tAWATER_SQMI\tINTPTLAT\tINTPTLONG          \n"
    text += "".join(f"{z}\t1\t1\t1\t1\t{lat}\t{lon}      \n" for z, lat, lon in rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("2024_Gaz_zcta_national.txt", text)
    return buf.getvalue()


# --- ZIP centres (FR-86) ---------------------------------------------------------------------


def test_load_zip_centroids_replaces_table():
    rows = [(f"{35000 + i:05d}", 33.5, -86.8) for i in range(1200)]
    assert zipcodes.load(data=gazetteer(rows)) == 1200
    assert zipcodes.load(data=gazetteer(rows[:1100])) == 1100
    assert ZipCentroid.objects.count() == 1100
    assert zipcodes.status()["count"] == 1100 and zipcodes.status()["at"]
    with pytest.raises(zipcodes.ZipLoadError, match="Only"):
        zipcodes.load(data=gazetteer(rows[:5]))
    with pytest.raises(zipcodes.ZipLoadError):
        zipcodes.load(data=b"not a zip")
    assert ZipCentroid.objects.count() == 1100  # a bad file leaves the table alone


def test_resolve_uses_table_then_geocoder(monkeypatch):
    ZipCentroid.objects.create(zip_code="35203", location=Point(-86.81, 33.52, srid=4326))
    assert zipcodes.resolve("35203").y == pytest.approx(33.52)
    from apps.accounts import places

    monkeypatch.setattr(
        places, "lookup", lambda q: (34.0, -86.0) if q.startswith("35999") else None
    )
    assert zipcodes.resolve("35999").x == pytest.approx(-86.0)
    assert zipcodes.resolve("abc") is None


def test_profile_zip_is_placed(client, monkeypatch):
    from tests.test_accounts import _profile_post, make_user

    ZipCentroid.objects.create(zip_code="35203", location=Point(-86.81, 33.52, srid=4326))
    user = make_user()
    client.force_login(user)
    assert (
        client.post("/accounts/profile/", _profile_post(**{"p-zip_code": "35203-1234"})).status_code
        == 302
    )
    user.refresh_from_db()
    assert user.zip_code == "35203" and user.zip_location.y == pytest.approx(33.52)
    bad = client.post("/accounts/profile/", _profile_post(**{"p-zip_code": "3520"}))
    assert "5-digit" in bad.content.decode()


# --- status and positions -------------------------------------------------------------------


def post(client, **data):
    return client.post("/accounts/presence/", json.dumps(data), content_type="application/json")


def at_minutes(m):
    return timezone.now() + timedelta(minutes=m)


def test_tracking_records_at_most_once_a_minute(client):
    sam = person("sam", "KD4SAM")
    client.force_login(sam)
    r = post(client, status="mobile").json()
    assert r["tracking"] and r["record"] and not r["share"]  # default: whenever tracking
    presence.update(sam, lat=33.5, lon=-86.8, accuracy=12, now=at_minutes(0))
    presence.update(sam, lat=33.6, lon=-86.8, now=at_minutes(0.5))  # too soon: ignored
    presence.update(sam, lat=33.7, lon=-86.8, now=at_minutes(1))
    assert LocationFix.objects.filter(user=sam).count() == 2
    p = UserPresence.objects.get(user=sam)
    assert p.location.y == pytest.approx(33.7)
    # Stopping keeps the history and the last position.
    r = post(client, tracking=False).json()
    assert not r["tracking"] and not r["record"]
    presence.update(sam, lat=40, lon=-80, now=at_minutes(5))  # not tracking: not recorded
    assert LocationFix.objects.filter(user=sam).count() == 2
    assert UserPresence.objects.get(user=sam).location is not None
    # Start again at will; Home keeps it (tracked at the Home place); Offline stops it;
    # ULS isn't available; nonsense refused.
    assert post(client, tracking=True).json()["tracking"]
    r = post(client, status="home").json()
    assert r["status"] == "home" and r["tracking"]
    assert not post(client, status="offline").json()["tracking"]
    assert post(client, status="uls").status_code == 400
    post(client, status="mobile")
    assert post(client, lat=999, lon=0).status_code == 400


def test_record_only_during_nets_setting(client, office):  # noqa: F811
    presence.save_config(record_mode="net")
    sam = person("sam", "KD4SAM")
    presence.update(sam, status="mobile")
    presence.update(sam, lat=33.5, lon=-86.8)
    assert not LocationFix.objects.filter(user=sam).exists()
    warning(office)
    net = service.activate(person("ncs", "K4NCS", role=True), "Net", [office])
    Station.objects.create(net=net, callsign="KD4SAM", user=sam, checked_in_at=timezone.now())
    assert presence.update(sam, lat=33.5, lon=-86.8)["record"]
    assert LocationFix.objects.filter(user=sam).count() == 1


def test_live_dot_ages_and_ages_out():
    sam = person("sam", "KD4SAM")
    presence.update(sam, status="mobile")
    presence.update(sam, lat=33.5, lon=-86.8, now=at_minutes(0))
    p = UserPresence.objects.get(user=sam)
    assert presence.live(p, at_minutes(2))["colour"] == "green"
    assert presence.live(p, at_minutes(10))["colour"] == "yellow"
    assert presence.live(p, at_minutes(30))["colour"] == "red"
    assert presence.live(p, at_minutes(59.9))["colour"] == "red"
    assert presence.live(p, at_minutes(61)) is None  # default age-out 1 h
    presence.save_settings(sam, age_out=240)
    p.refresh_from_db()
    assert presence.live(p, at_minutes(120))["colour"] == "gray"
    with pytest.raises(presence.PresenceError):
        presence.save_settings(sam, age_out=7)


def test_history_limits_and_purge():
    sam, kim = person("sam", "KD4SAM"), person("kim", "KD4KIM")
    assert presence.history_choices() == [5, 7, 14, 30]
    presence.save_settings(kim, days=5)
    with pytest.raises(presence.PresenceError):
        presence.save_settings(kim, days=60)  # above the site's limit
    now = timezone.now()
    for user in (sam, kim):
        for days in (1, 6, 40):
            LocationFix.objects.create(user=user, at=now - timedelta(days=days),
                                       location=Point(-86.8, 33.5, srid=4326))  # fmt: skip
    assert presence.purge(now) == 3  # sam's 40-day one; kim's 6- and 40-day ones
    assert LocationFix.objects.filter(user=sam).count() == 2
    assert LocationFix.objects.filter(user=kim).count() == 1
    presence.save_config(history_days=7)
    assert presence.history_choices() == [5, 7]


def test_profile_tracking_settings(client):
    sam = person("sam", "KD4SAM")
    client.force_login(sam)
    page = client.get("/accounts/profile/").content.decode()
    assert 'id="tracking"' in page and "Keep my location history for" in page
    client.post(
        "/accounts/tracking/", {"at_sign_in": "start", "age_out": "120", "history_days": "14"}
    )
    p = UserPresence.objects.get(user=sam)
    assert (p.at_sign_in, p.age_out_minutes, p.history_days) == ("start", 120, 14)
    LocationFix.objects.create(user=sam, at=timezone.now(), location=Point(-86.8, 33.5, srid=4326))
    client.post("/accounts/tracking/", {"delete_history": "1"})
    assert not LocationFix.objects.filter(user=sam).exists()


def test_sign_in_choice_reaches_the_first_map(client):
    sam = person("sam", "KD4SAM")
    presence.save_settings(sam, at_sign_in="start")
    client.post("/accounts/login/", {"login": "sam", "password": "x"})
    first = client.get("/").content.decode()
    assert '"signIn": "start"' in first
    assert '"signIn": ""' in client.get("/").content.decode()  # only the first map


# --- who sees the trail ---------------------------------------------------------------------


def test_trail_visibility(client, office):  # noqa: F811
    from django.contrib.auth.models import Group

    from apps.accounts import trail

    sam = person("sam", "KD4SAM")
    now = timezone.now()
    LocationFix.objects.create(
        user=sam, at=now - timedelta(hours=3), location=Point(-86.8, 33.5, srid=4326)
    )
    LocationFix.objects.create(
        user=sam, at=now - timedelta(minutes=10), location=Point(-86.7, 33.6, srid=4326)
    )
    spotter = person("vic", "KD4VIC")
    assert trail.fixes(spotter, sam) is None
    assert len(trail.fixes(sam, sam)) == 2
    ps = person("ps", "K4PS")
    ps.groups.add(Group.objects.get_or_create(name="public_safety")[0])
    assert len(trail.fixes(ps, sam)) == 2
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get_or_create(name="moderator")[0])
    assert trail.fixes(mod, sam) is None  # moderators: only if shared
    # Net control: only while checked in to their net.
    warning(office)
    ncs = person("ncs", "K4NCS")
    net = service.activate(ncs, "Net", [office])
    Station.objects.create(
        net=net, callsign="KD4SAM", user=sam, checked_in_at=now - timedelta(minutes=30)
    )
    assert len(trail.fixes(ncs, sam)) == 1
    # Shared with spotters.
    sam.profile_sharing = {"trail": "spotters"}
    sam.save()
    assert len(trail.fixes(spotter, sam)) == 2
    client.force_login(spotter)
    page = client.get(f"/people/{sam.pk}/trail/?hours=24").content.decode()
    assert "2 positions" in page and "trail-config" in page
    assert 'referrerPolicy: "strict-origin-when-cross-origin"' in page  # OSM tile policy
    # The map's trail toggle asks for the points alone.
    data = client.get(f"/people/{sam.pk}/trail/?hours=24&format=json").json()
    assert data["name"] == "KD4SAM" and len(data["points"]) == 2
    sam.profile_sharing = {}
    sam.save()
    assert client.get(f"/people/{sam.pk}/trail/").status_code == 403
    assert client.get(f"/people/{sam.pk}/trail/?format=json").json()["error"]


def test_net_map_live_dot_with_age(client, office):  # noqa: F811
    warning(office)
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [office])
    sam = person("sam", "KD4SAM")
    Station.objects.create(net=net, callsign="KD4SAM", user=sam, checked_in_at=timezone.now())
    presence.update(sam, status="on_site")
    presence.update(sam, lat=33.6, lon=-86.7, accuracy=8, now=at_minutes(-7))
    client.force_login(ncs)
    (feature,) = client.get(f"/net/{net.pk}/map/").json()["stations"]["features"]
    props = feature["properties"]
    assert props["self"] == "On site" and props["located"] == "live" and props["age"] == "yellow"
    assert props["trailUrl"] == f"/people/{sam.pk}/trail/"
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "age-dot age-yellow" in page and f"/people/{sam.pk}/trail/?net={net.pk}" in page
    assert "data-trail-toggle" in page
    # Aged out (default 1 h): not shown.
    UserPresence.objects.filter(user=sam).update(located_at=at_minutes(-70))
    assert client.get(f"/net/{net.pk}/map/").json()["stations"]["features"] == []


@pytest.mark.urls("spotter.urls_admin")
def test_config_map_location_settings(admin_client):
    page = admin_client.get("/config/map/").content.decode()
    assert "Location tracking" in page and "Only while checked in" in page
    admin_client.post("/config/map/location/", {"record_mode": "net", "history_days": "60"})
    assert presence.config() == {"record_mode": "net", "history_days": 60}
    admin_client.post("/config/map/location/", {"record_mode": "x", "history_days": "3"})
    assert presence.config()["record_mode"] == "net"


def test_map_config_has_me(client):
    sam = person("sam", "KD4SAM")
    sam.zip_code, sam.zip_location = "35203", Point(-86.81, 33.52, srid=4326)
    sam.save()
    client.force_login(sam)
    page = client.get("/").content.decode()
    assert '"presenceUrl": "/accounts/presence/"' in page and '"zip": [33.52, -86.81]' in page
    assert "js/me.js" in page and "data-nearest" in page


def test_home_and_work_are_the_saved_places_for_net_control(client, office):  # noqa: F811
    from apps.accounts.models import SavedPlace

    warning(office)
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [office])
    sam = person("sam", "KD4SAM")
    Station.objects.create(net=net, callsign="KD4SAM", user=sam, checked_in_at=timezone.now())
    SavedPlace.objects.create(user=sam, kind="home", location=Point(-86.5, 33.1, srid=4326))
    presence.update(sam, status="mobile")
    presence.update(sam, lat=34.0, lon=-87.0, now=at_minutes(-200))  # an old device fix
    r = presence.update(sam, status="home")
    assert r["status"] == "home" and r["tracking"]  # still tracking, at the Home place
    presence.update(sam, lat=34.0, lon=-87.0)  # the device is ignored at Home
    presence.update(sam, status="home")  # still there: not recorded again
    assert list(LocationFix.objects.filter(user=sam).values_list("status", flat=True)
                .order_by("at")) == ["mobile", "home"]  # fmt: skip
    assert UserPresence.objects.get(user=sam).location.x == pytest.approx(-86.5)
    client.force_login(ncs)
    props = client.get(f"/net/{net.pk}/map/").json()["stations"]["features"][0]
    assert props["geometry"]["coordinates"] == [-86.5, 33.1]  # Home, never ages out
    assert props["properties"]["located"] == "static" and props["properties"]["age"] == "static"
    # Work: Work, else Home.
    presence.update(sam, status="work")
    props = client.get(f"/net/{net.pk}/map/").json()["stations"]["features"][0]
    assert props["geometry"]["coordinates"] == [-86.5, 33.1]
    SavedPlace.objects.create(user=sam, kind="work", location=Point(-86.8, 33.5, srid=4326))
    props = client.get(f"/net/{net.pk}/map/").json()["stations"]["features"][0]
    assert props["geometry"]["coordinates"] == [-86.8, 33.5]
    assert "age-dot age-static" in client.get(f"/net/{net.pk}/").content.decode()
    # Not tracking: still at the place, nothing more recorded.
    presence.update(sam, tracking=False)
    presence.update(sam, status="home")
    assert LocationFix.objects.filter(user=sam).count() == 2
    props = client.get(f"/net/{net.pk}/map/").json()["stations"]["features"][0]
    assert props["geometry"]["coordinates"] == [-86.5, 33.1]


# --- departing / arrived (net) ---------------------------------------------------------------


def depart(client, net, **data):
    return client.post(
        f"/net/{net.pk}/en-route/", json.dumps(data), content_type="application/json"
    )


def test_departing_and_arrived_are_logged_for_net_control(client, office):  # noqa: F811
    from apps.accounts.models import SavedPlace
    from apps.nets.models import LogEntry

    warning(office)
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [office])
    sam = person("sam", "KD4SAM")
    SavedPlace.objects.create(user=sam, kind="home", location=Point(-86.5, 33.1, srid=4326))
    client.force_login(sam)
    # Not checked in: refused, and no net section in the menu.
    assert depart(client, net, place="home").status_code == 400
    assert '"net": null' in client.get("/").content.decode()
    Station.objects.create(net=net, callsign="KD4SAM", user=sam, checked_in_at=timezone.now())
    assert f'"url": "/net/{net.pk}/en-route/"' in client.get("/").content.decode()
    presence.update(sam, status="home")
    assert depart(client, net, place="other", destination="  ").status_code == 400
    assert depart(client, net, place="other", destination="Shelter", eta="999").status_code == 400
    r = depart(client, net, place="other", destination="Hwy 31 & I-65", eta="20", track=True).json()
    assert r["status"] == "in_service" and r["tracking"]
    assert r["enRoute"]["to"] == "Hwy 31 & I-65" and r["enRoute"]["eta"]
    line = LogEntry.objects.filter(net=net, kind="departing").get()
    assert line.station_callsign == "KD4SAM"
    assert line.text == "for Hwy 31 & I-65 · ETA 20 min · In service"
    # Net control sees it on the roster and the map.
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "On the way to <b>Hwy 31 &amp; I-65</b>" in page and "net-act" in page
    # Arrived (their own button): logged, status On site.
    client.force_login(sam)
    r = depart(client, net, action="arrive").json()
    assert r["status"] == "on_site" and r["enRoute"] is None
    assert LogEntry.objects.get(net=net, kind="arrived").text == "at Hwy 31 & I-65"
    assert depart(client, net, action="arrive").status_code == 400  # not on the way
    # Home from the list, departing with another status (default: the current moving one);
    # a status not in the list is refused. Net control can log the arrival too.
    assert depart(client, net, place="home", status="home").status_code == 400
    r = depart(client, net, place="home", status="responding", track=False).json()
    assert r["status"] == "responding" and not r["tracking"]
    assert (
        LogEntry.objects.filter(net=net, kind="departing").first().text == "for Home · Responding"
    )
    client.force_login(ncs)
    st = Station.objects.get(net=net, callsign="KD4SAM")
    assert client.post(f"/net/{net.pk}/act/arrived/", {"station": st.pk}).status_code == 200
    st.refresh_from_db()
    assert st.en_route_to == "" and LogEntry.objects.filter(kind="arrived").count() == 2
