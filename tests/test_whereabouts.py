"""People positions (owner request 2026-12-18): one best-known position per person."""

from datetime import timedelta

import pytest
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.utils import timezone

from apps.accounts.models import SavedPlace, UserPhone, UserPresence
from apps.placefiles.models import FeedKey, Placefile
from apps.placefiles.parse import parse
from apps.uls.models import License
from apps.whereabouts import config, resolve, spotternet

from .test_uls import base_file, load_bytes
from .test_uls import on as uls_on

NOW = timezone.now()


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    cache.clear()
    monkeypatch.setattr(resolve, "_aprs", lambda minutes: [])
    yield
    cache.clear()


def sn_placefile(*spotters, fetched=None):
    """A stored Spotter Network placefile copy: (lat, lon, hover) per spotter."""
    items = []
    for lat, lon, hover in spotters:
        items.append({"type": "icon", "object": [lat, lon], "at": [0, 0], "hover": hover,
                      "file": 1, "icon": 1})  # fmt: skip
    return Placefile.objects.create(
        name="SpotterNetwork", kind="url", url="https://www.spotternetwork.org/feeds/gr.txt",
        parsed={"items": items}, fetched_at=fetched or NOW, refresh_seconds=60,
    )  # fmt: skip


def stamp(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S UTC")


@pytest.fixture
def members(django_user_model):
    def make(username, **fields):
        return django_user_model.objects.create_user(username, password="x", **fields)

    return make


# --- reading Spotter Network ----------------------------------------------------------------


def test_spotter_network_hover_text():
    full = ("Reported By: Jane Doe\nMobile\n2026-12-18 13:45:02 UTC\nEmail: Jane@Example.com\n"
            "Phone: (555) 555-1234\nHam: kd4abc\nNote: chasing")  # fmt: skip
    out = spotternet.parse_hover(full)
    assert (out["name"], out["email"], out["phone"], out["callsign"]) == (
        "Jane Doe",
        "jane@example.com",
        "5555551234",
        "KD4ABC",
    )
    assert out["at"].isoformat() == "2026-12-18T13:45:02+00:00"
    short = spotternet.parse_hover("Reported By: KD4PAT\nStationary\n12:01:00 UTC",
                                   fetched=NOW.replace(hour=12, minute=30))  # fmt: skip
    assert short["callsign"] == "KD4PAT" and short["name"] == ""
    assert (short["at"].hour, short["at"].minute) == (12, 1)
    named = spotternet.parse_hover("Reported By: Bob Smith WQAB123")
    assert (named["name"], named["callsign"]) == ("Bob Smith", "WQAB123")


def test_spotter_network_copy_is_only_read(members, monkeypatch):
    marked = []
    monkeypatch.setattr("apps.placefiles.demand.mark", lambda pk, s: marked.append(pk))
    pf = sn_placefile((36.1, -86.7, f"Reported By: Old\n{stamp(300)}"),
                      (36.2, -86.6, f"Reported By: New\n{stamp(5)}"))  # fmt: skip
    found = spotternet.spotters(config.get(), NOW - timedelta(minutes=120))
    assert [s["name"] for s in found] == ["New"] and marked == [pf.pk]  # kept fresh, not fetched


# --- the rules ------------------------------------------------------------------------------


def test_newest_current_position_wins_then_home_then_fcc(members, monkeypatch):
    uls_on()
    load_bytes(base_file())
    License.objects.filter(callsign="K4AAA").update(location=Point(-86.78, 36.16, srid=4326),
                                                    precision="address")  # fmt: skip
    alice = members("alice", callsign="K4AAA", email="alice@example.com", first_name="Alice",
                    last_name="Able")  # fmt: skip
    UserPresence.objects.create(user=alice, location=Point(-86.0, 36.0, srid=4326),
                                located_at=NOW - timedelta(minutes=30))  # fmt: skip
    monkeypatch.setattr(resolve, "_aprs", lambda m: [("K4AAA", NOW - timedelta(minutes=5),
                                                      36.5, -86.5)])  # fmt: skip
    placed, covered = resolve.placed("licensed")
    [(person, source, at, lat, lon)] = placed
    assert (person.name, source, lat) == ("Alice Able", "aprs", 36.5) and "K4AAA" in covered
    # GMRS and no-licence views never use APRS; Alice isn't GMRS, so isn't shown there.
    assert resolve.best(person, "gmrs")[0] == "app"
    assert resolve.best(person, "everyone")[0] == "aprs"  # Everyone: the newest of the three
    # Nothing current: Home only if she allows it, else her FCC address (added by the map).
    cache.clear()
    monkeypatch.setattr(resolve, "_aprs", lambda m: [])
    UserPresence.objects.filter(user=alice).update(located_at=NOW - timedelta(hours=5))
    SavedPlace.objects.create(user=alice, kind="home", location=Point(-87.0, 36.3, srid=4326))
    assert resolve.placed("licensed")[0] == []
    alice.home_in_positions = True
    alice.save()
    cache.clear()
    [(_, source, _, lat, _)] = resolve.placed("licensed")[0]
    assert (source, lat) == ("home", 36.3)


def test_spotter_network_matching_order(members):
    bob = members("bob", callsign="N4BOB", email="bob@example.com")
    carol = members("carol", email="carol@example.com")
    UserPhone.objects.create(user=carol, number="+15555550100", is_primary=True)
    dave = members("dave", first_name="Dave", last_name="Doe")
    members("dave2", first_name="Erin", last_name="Twin")
    members("erin2", first_name="Erin", last_name="Twin")  # two Erin Twins: no name match
    sn_placefile(
        (35.0, -86.0, f"Reported By: Someone\n{stamp(2)}\nHam: N4BOB"),
        (35.1, -86.1, f"Reported By: Carol C\n{stamp(2)}\nPhone: 555-555-0100"),
        (35.2, -86.2, f"Reported By: dave  doe\n{stamp(2)}"),
        (35.3, -86.3, f"Reported By: Erin Twin\n{stamp(2)}"),
        (35.4, -86.4, f"Reported By: Frank Free\n{stamp(2)}\nHam: KF4FRK"),
    )
    people = resolve.gather()
    assert people[f"u{bob.pk}"].positions[0][1] == "sn"
    assert people[f"u{carol.pk}"].positions[0][2] == 35.1  # by phone
    assert people[f"u{dave.pk}"].positions[0][2] == 35.2  # by name
    assert people["serin twin"].positions[0][2] == 35.3  # not matched: on their own
    frank = people["cKF4FRK"]
    assert frank.amateur == "KF4FRK" and frank.user_id is None
    shows = {s: {p.name or p.amateur for p, *_ in resolve.placed(s)[0]} for s in resolve.SHOWS}
    assert "Erin Twin" in shows["spotters"] and "Frank Free" in shows["amateur"]
    assert "Erin Twin" not in shows["licensed"] and "Carol C" not in shows["licensed"]
    # Everyone: all of them together (not split).
    assert shows["everyone"] == shows["licensed"] | shows["spotters"]


# --- who sees it ----------------------------------------------------------------------------


BOX = "?bbox=-90,34,-84,38"


def test_layer_for_administrators_by_default(client, members, admin_user):
    viewer = members("viewer")
    client.force_login(viewer)
    assert client.get("/map/people/" + BOX).status_code == 404
    config.save(enabled=True)
    assert client.get("/map/people/" + BOX).status_code == 404  # administrators only
    client.force_login(admin_user)
    data = client.get("/map/people/" + BOX + "&show=licensed").json()
    assert data["people"] == [] and "FCC" in data["note"]  # 6° wide: no FCC addresses
    config.save(audience="signed_in")
    client.force_login(viewer)
    assert client.get("/map/people/" + BOX).status_code == 200


def test_map_adds_fcc_addresses_when_zoomed_in(client, admin_user):
    uls_on()
    load_bytes(base_file())
    License.objects.filter(callsign__in=["K4AAA", "WQZ123"]).update(
        location=Point(-86.78, 36.16, srid=4326), precision="address")  # fmt: skip
    config.save(enabled=True)
    client.force_login(admin_user)
    box = "?bbox=-87.5,35.5,-86,36.5"
    calls = {p["amateur"] or p["gmrs"] for p in client.get("/map/people/" + box).json()["people"]}
    assert calls == {"K4AAA"}  # GMRS isn't kept unless the ULS settings keep it
    gmrs = client.get("/map/people/" + box + "&show=gmrs").json()["people"]
    assert gmrs == []


def test_everyone_at_any_zoom_and_the_last_24_hours(client, admin_user, members, monkeypatch):
    uls_on()
    load_bytes(base_file())
    License.objects.filter(callsign="K4AAA").update(location=Point(-86.78, 36.16, srid=4326),
                                                    precision="address")  # fmt: skip
    config.save(enabled=True)
    client.force_login(admin_user)
    wide = "?bbox=-120,25,-70,49"
    calls = {p["amateur"] for p in client.get("/map/people/" + wide).json()["people"]}
    assert "K4AAA" in calls  # Everyone: FCC addresses however far out
    assert client.get("/map/people/" + wide + "&show=amateur").json()["people"] == []
    # The last 24 hours: only those heard from (a 5-hour-old APRS position counts).
    old = [("KF4OLD", NOW - timedelta(hours=5), 36.0, -86.0)]
    monkeypatch.setattr(resolve, "_aprs", lambda m: old if m >= 1440 else [])
    cache.clear()
    recent = client.get("/map/people/" + wide + "&show=recent").json()["people"]
    assert [(p["amateur"], p["source"]) for p in recent] == [("KF4OLD", "aprs")]
    assert "KF4OLD" not in {
        p["amateur"] for p in client.get("/map/people/" + wide).json()["people"]
    }


def test_home_or_work_status_is_current_as_of_last_seen(members):
    from apps.accounts.presence import update

    home = Point(-87.0, 36.3, srid=4326)
    pat = members("pat", callsign="KD4PAT")
    SavedPlace.objects.create(user=pat, kind="home", location=home)
    update(pat, status="home", tracking=True, now=NOW - timedelta(hours=10))
    pres = UserPresence.objects.get(user=pat)
    if pres.location is None:  # this site doesn't record at Home: as if it did
        then = NOW - timedelta(hours=10)
        UserPresence.objects.filter(user=pat).update(location=home, located_at=then)
    type(pat).objects.filter(pk=pat.pk).update(last_seen_at=NOW - timedelta(minutes=10))
    [(person, source, at, lat, _)] = resolve.placed("everyone")[0]
    assert (source, lat) == ("place", 36.3) and at > NOW - timedelta(minutes=11)
    type(pat).objects.filter(pk=pat.pk).update(last_seen_at=NOW - timedelta(hours=5))
    cache.clear()
    assert resolve.placed("everyone")[0] == []  # 5 h ago: not current (no Home opt-in)
    assert resolve.placed("recent")[0][0][1] == "place"  # but heard from today


def test_unlocated_licences_at_their_zip_code_centre(client, admin_user):
    from apps.core.models import ZipCentroid
    from apps.uls.models import Precision

    uls_on()
    load_bytes(base_file())
    ZipCentroid.objects.create(zip_code="37201", location=Point(-86.78, 36.16, srid=4326))
    License.objects.filter(callsign="K4AAA").update(location=None, precision=Precision.PENDING,
                                                    zip_code="37201-1234")  # fmt: skip
    config.save(enabled=True)
    client.force_login(admin_user)
    box = "?bbox=-87.5,35.5,-86,36.5"
    [p] = [p for p in client.get("/map/people/" + box).json()["people"] if p["amateur"] == "K4AAA"]
    assert (p["source"], p["lat"]) == ("ulszip", 36.16)
    License.objects.filter(callsign="K4AAA").update(precision=Precision.HIDDEN)
    people = client.get("/map/people/" + box).json()["people"]
    assert not [p for p in people if p["amateur"] == "K4AAA"]  # left off by an administrator


def test_people_placefile(client, admin_user, members):
    config.save(enabled=True)
    sn_placefile((35.0, -86.0, f"Reported By: Frank Free\n{stamp(2)}\nHam: KF4FRK"))
    client.force_login(admin_user)
    client.post("/accounts/placefiles/links/", {"action": "new"})
    key = FeedKey.objects.get(user=admin_user).key
    response = client.get(f"/gr/{key}/people.txt?show=amateur&lat=35&lon=-86")
    assert response.status_code == 200
    parsed = parse(response.content.decode())
    assert parsed["skipped"] == 0 and "People positions" in parsed["title"]
    assert any("KF4FRK" in (i.get("hover") or "") for i in parsed["items"])
    page = client.get("/places/gr/").content.decode()
    assert f"/gr/{key}/people.txt?show=gmrs" in page
    viewer = members("viewer2")
    FeedKey.objects.create(user=viewer, key="b" * 43)
    assert client.get(f"/gr/{'b' * 43}/people.txt").status_code == 404  # not for them


def test_home_opt_in_on_places_page(client, members):
    me = members("me")
    client.force_login(me)
    client.post("/accounts/places/", {"home_in_positions_shown": "1", "home_in_positions": "1"})
    me.refresh_from_db()
    assert me.home_in_positions
    client.post("/accounts/places/", {"home_in_positions_shown": "1"})
    me.refresh_from_db()
    assert not me.home_in_positions


@pytest.mark.urls("spotter.urls_admin")
def test_config_page(admin_client):
    page = admin_client.get("/config/people/").content.decode()
    assert "People positions" in page and "No Spotter Network placefile" in page
    admin_client.post("/config/people/", {"enabled": "on", "audience": "managers",
                                          "window": "60", "feed_radius": "100"})  # fmt: skip
    cfg = config.get()
    assert (cfg["enabled"], cfg["audience"], cfg["window"], cfg["feed_radius"]) == (
        True,
        "managers",
        60,
        100,
    )
    assert "Right now" in admin_client.get("/config/people/").content.decode()
