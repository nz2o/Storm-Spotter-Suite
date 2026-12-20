"""Who and what is inside an NWS alert (owner request 2026-12-19): the alert pop-up's table,
the Slack post's list, My Alerts and the Tornado Warning direct message."""

from datetime import timedelta

import pytest
from django.contrib.gis.geos import Point, Polygon
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import SavedPlace, User, UserPresence
from apps.alerts.models import Alert, SpcProduct
from apps.aprs import messages as aprs_messages
from apps.aprs.models import AprsMessage
from apps.placefiles.models import PlaceItem, PlaceList
from apps.slack import blocks
from apps.slack.decide import Action
from apps.uls.models import License
from apps.whereabouts import config, inside, mine, resolve

from .test_live_map import make_alert
from .test_uls import base_file, load_bytes
from .test_uls import on as uls_on

pytestmark = pytest.mark.django_db
NOW = timezone.now()
IN = Point(-86.5, 33.5, srid=4326)  # inside test_live_map.SQUARE
OUT = Point(-80.0, 30.0, srid=4326)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    cache.clear()
    monkeypatch.setattr(resolve, "_aprs", lambda minutes: [])
    yield
    cache.clear()


@pytest.fixture
def members(django_user_model):
    def make(username, **fields):
        return django_user_model.objects.create_user(username, password="x", **fields)

    return make


def tracked(user, point, minutes_ago=2, status="mobile"):
    UserPresence.objects.update_or_create(user=user, defaults={
        "location": point, "located_at": NOW - timedelta(minutes=minutes_ago),
        "status": status, "tracking": True,
    })  # fmt: skip


def people_on(**more):
    config.save(**{"enabled": True, "audience": "signed_in", **more})


def place_list(name, points, owner=None, in_alerts=True):
    public = owner is None
    lst = PlaceList.objects.create(
        name=name, owner=owner, status="public" if public else "private", in_alerts=in_alerts
    )
    for item_name, geom in points:
        PlaceItem.objects.create(list=lst, name=item_name, geom=geom)
    return lst


def test_only_what_is_inside_is_listed(members):
    people_on()
    alice = members("alice", first_name="Alice", last_name="Able", callsign="K4AAA")
    bob = members("bob", first_name="Bob", callsign="K4BBB")
    tracked(alice, IN)
    tracked(bob, OUT)
    carol = members("carol", first_name="Carol", home_in_positions=True)
    SavedPlace.objects.create(user=carol, kind="work", location=IN)
    dave = members("dave", first_name="Dave")  # didn't allow it: his Home isn't listed
    SavedPlace.objects.create(user=dave, kind="home", location=IN)
    area = Polygon(((-86.6, 33.4), (-86.4, 33.4), (-86.4, 33.6), (-86.6, 33.6),
                    (-86.6, 33.4)), srid=4326)  # fmt: skip
    place_list("EOCs", [("County EOC", IN), ("Far EOC", OUT), ("Fairgrounds", area)])
    place_list("Not chosen", [("Hidden", IN)], in_alerts=False)
    alert = make_alert("Tornado Warning", "A")
    data = inside.shared(alert)
    assert [(r["name"], r["calls"], r["source"]) for r in data["people"]] == [
        ("Alice Able", ["K4AAA"], "app")
    ]
    assert [(r["name"], r["where"]) for r in data["homes"]] == [("Carol", "Work")]
    assert [r["name"] for r in data["places"]] == ["County EOC", "Fairgrounds"]


def test_fcc_licensees_counted_and_listed_in_the_app_for_warnings(members):
    uls_on()
    load_bytes(base_file())
    License.objects.filter(callsign="K4AAA").update(location=IN, precision="address")
    people_on()
    viewer = members("viewer")
    warning = make_alert("Tornado Warning", "W")
    watch = make_alert("Tornado Watch", "T")
    seen = inside.for_viewer(warning, viewer)
    assert seen["fcc_count"] == 1 and [r["calls"] for r in seen["fcc"]] == [["K4AAA"]]
    seen = inside.for_viewer(watch, viewer)
    assert seen["fcc_count"] == 1 and seen["fcc"] == []  # a watch: counted only


def test_viewers_see_people_only_if_allowed_and_their_own_places(members, client):
    people_on(audience="admins")
    alice = members("alice", first_name="Alice")
    tracked(alice, IN)
    viewer = members("viewer")
    SavedPlace.objects.create(user=viewer, kind="home", location=IN)  # not opted in: still theirs
    place_list("Mine", [("Grandma's", IN)], owner=viewer)
    place_list("Theirs", [("Not mine", IN)], owner=alice)
    alert = make_alert("Severe Thunderstorm Warning", "S")
    seen = inside.for_viewer(alert, viewer)
    assert not seen["people_shown"]
    assert [(r["name"], r["source"]) for r in seen["rows"]] == [
        ("viewer", "home_place"),
        ("Grandma's", "list"),
    ]
    client.force_login(viewer)
    page = client.get(f"/alerts/{alert.pk}/").content.decode()
    assert "Inside now" in page and "Grandma" in page and "Not mine" not in page
    # Signed out: public lists only, no people.
    client.logout()
    page = client.get(f"/alerts/{alert.pk}/").content.decode()
    assert "Grandma" not in page and "Alice" not in page


def test_alert_popup_table_has_profile_links(members, client):
    people_on()
    alice = members("alice", first_name="Alice", callsign="K4AAA")
    tracked(alice, IN)
    viewer = members("viewer")
    alert = make_alert("Tornado Warning", "A")
    client.force_login(viewer)
    page = client.get(f"/alerts/{alert.pk}/").content.decode()
    assert "Alice" in page and "K4AAA" in page and f"/people/{alice.pk}/" in page
    assert "The app (live tracking)" in page


def test_slack_list_only_when_turned_on(members, settings):
    settings.PUBLIC_BASE_URL = "https://sss.example"
    people_on()
    alice = members("alice", first_name="Alice", callsign="K4AAA")
    tracked(alice, IN)
    place_list("EOCs", [("County EOC", IN)])
    alert = make_alert("Tornado Warning", "A")
    assert inside.slack_text(alert) == ""
    config.save(alert_slack=True, alert_slack_max=10)
    cache.clear()
    text = inside.slack_text(alert)
    assert text.startswith("*Inside now*") and "Alice" in text and "(K4AAA)" in text
    assert f"<https://sss.example/people/{alice.pk}/|Alice>" in text
    assert "County EOC" not in text  # place lists stay in the app (owner decision 2026-12-19)
    _fallback, out = blocks.alert_message(alert, alert.latest_version, Action.NEW, inside=text)
    assert any("Inside now" in str(b) for b in out)
    _fallback, out = blocks.alert_message(alert, alert.latest_version, Action.CANCELLED,
                                          inside=text)  # fmt: skip
    assert not any("Inside now" in str(b) for b in out)


def test_slack_counts_fcc_licensees_and_lists_only_live_and_home_work(members):
    uls_on()
    load_bytes(base_file())
    License.objects.filter(callsign="K4AAA").update(location=IN, precision="address")
    people_on(alert_slack=True, alert_slack_max=10)
    carol = members("carol", first_name="Carol", home_in_positions=True)
    SavedPlace.objects.create(user=carol, kind="work", location=IN)
    place_list("EOCs", [("County EOC", IN)])
    alert = make_alert("Tornado Warning", "W")
    text = inside.slack_text(alert)
    assert "K4AAA" not in text and "Also 1 FCC licensee at their license address." in text
    assert "Carol" in text and "County EOC" not in text
    assert [p["kind"] for p in inside.slack_points(alert)] == ["place"]  # Carol's Work
    assert "County EOC" in str(inside.for_viewer(alert, carol)["rows"])  # still in the app


def test_slack_list_is_capped(members):
    people_on(alert_slack=True, alert_slack_max=10)
    for i in range(12):
        tracked(members(f"p{i}", first_name=f"P{i:02d}"), IN)
    text = inside.slack_text(make_alert("Tornado Warning", "A"))
    assert "…and 2 more" in text and text.count("\n• ") == 10


def test_my_alerts(members, client):
    me = members("me")
    client.force_login(me)
    make_alert("Tornado Warning", "A")
    page = client.get("/alerts/mine/").content.decode()
    assert "Position tracking is required" in page
    tracked(me, IN)
    page = client.get("/alerts/mine/").content.decode()
    assert "Tornado Warning" in page and "The app (live tracking)" in page
    assert 'data-my-position="33.5,-86.5"' in page
    tracked(me, OUT)
    page = client.get("/alerts/mine/").content.decode()
    assert "No active alerts where you are" in page
    assert "My Alerts" in client.get("/").content.decode()
    client.logout()
    assert client.get("/alerts/mine/").status_code == 204


def test_position_newest_then_fcc_then_last_set_place(members, monkeypatch):
    me = members("me", callsign="K4AAA")
    tracked(me, OUT, minutes_ago=30)
    monkeypatch.setattr(resolve, "_aprs", lambda m: [("K4AAA", NOW - timedelta(minutes=5),
                                                      IN.y, IN.x)])  # fmt: skip
    where = mine.my_position(me, NOW)
    assert (where["source"], where["lat"]) == ("aprs", IN.y)  # the newest
    # All over an hour old: the FCC license address.
    cache.clear()
    monkeypatch.setattr(resolve, "_aprs", lambda m: [])
    UserPresence.objects.filter(user=me).update(located_at=NOW - timedelta(minutes=90))
    uls_on()
    load_bytes(base_file())
    License.objects.filter(callsign="K4AAA").update(location=IN, precision="address")
    assert mine.my_position(me, NOW)["source"] == "uls"
    # Their own limit: 2 hours keeps the app's position.
    me.my_alerts_stale_minutes = 120
    assert mine.my_position(me, NOW)["source"] == "app"
    # No license: Home or Work, whichever was set last; nothing at all: the old position.
    me.my_alerts_stale_minutes = 60
    License.objects.filter(callsign="K4AAA").update(location=None)
    assert mine.my_position(me, NOW)["old"]
    SavedPlace.objects.create(user=me, kind="work", location=OUT)
    SavedPlace.objects.create(user=me, kind="home", location=IN)
    assert mine.my_position(me, NOW)["source"] == "home_place"
    SavedPlace.objects.filter(user=me, kind="work").update(updated_at=NOW + timedelta(minutes=1))
    assert mine.my_position(me, NOW)["source"] == "work_place"


def test_my_alerts_include_outlooks(members, client):
    me = members("me")
    tracked(me, IN)
    square = {"type": "Polygon",
              "coordinates": [[[-87, 33], [-86, 33], [-86, 34], [-87, 34], [-87, 33]]]}  # fmt: skip

    def layer(label, dn=3):
        return {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"DN": dn, "LABEL": label}, "geometry": square}
            ],
        }

    SpcProduct.objects.create(
        kind="D1", series_key="D1-x", issued_at=NOW, valid_from=NOW,
        valid_to=NOW + timedelta(hours=6), source_url="https://www.spc.noaa.gov/x",
        received_at=NOW, raw={"cat": layer("SLGT"), "torn": layer("0.05", 2)},
    )  # fmt: skip
    client.force_login(me)
    page = client.get("/alerts/mine/").content.decode()
    assert "Day 1 Convective Outlook: Slight Risk" in page and "Tornado 5%" in page


class FakeBot:
    def __init__(self):
        self.sent = []

    def post(self, channel, text, blocks):
        self.sent.append((channel, text))


def test_direct_messages_for_chosen_alert_types(members, monkeypatch):
    bot = FakeBot()
    monkeypatch.setattr(aprs_messages, "_bot", lambda: bot)
    inner = members("inner", slack_user_id="UIN")  # Tornado Warning by default
    tracked(inner, IN)
    off = members("off", slack_user_id="UOFF", dm_events=[])
    tracked(off, IN)
    storms = members("storms", slack_user_id="USVR", dm_events=["Severe Thunderstorm Warning"])
    tracked(storms, IN)
    outer = members("outer", slack_user_id="UOUT")
    tracked(outer, OUT)
    unlinked = members("unlinked")
    tracked(unlinked, IN)
    make_alert("Severe Thunderstorm Warning", "S")
    assert mine.alert_dms() == 1 and bot.sent[0][0] == "USVR"
    make_alert("Tornado Warning", "A")
    assert mine.alert_dms() == 1
    channel, text = bot.sent[1]
    assert channel == "UIN" and "inside a Tornado Warning" in text and "take shelter" in text
    assert mine.alert_dms() == 0  # once per alert
    Alert.objects.update(status="cancelled")
    assert mine.alert_dms() == 0


def test_my_alerts_settings(members, client):
    me = members("me")
    client.force_login(me)
    assert User.objects.get(pk=me.pk).dm_events == ["Tornado Warning"]
    page = client.get(reverse("places-tracking")).content.decode()
    assert "Slack direct messages when I'm inside" in page
    client.post(reverse("account_tracking"), {
        "alerts_form": "1", "dm_events": ["Flood Warning", "Not a real type"],
        "my_alerts_stale_minutes": "240", "toast_aprs": "on",
    })  # fmt: skip
    me.refresh_from_db()
    assert me.dm_events == ["Flood Warning"] and me.my_alerts_stale_minutes == 240
    assert me.toast_aprs and not me.toast_my_alerts
    assert "notices.js" in client.get("/").content.decode()
    assert "isn't linked to Slack" in page and "data-dm-all" in page


def test_slack_link_filled_in_from_sign_in(members, client):
    from allauth.socialaccount.models import SocialAccount

    from apps.slack.models import SlackConfig

    SlackConfig.objects.filter(pk=1).update(team_id="TOURS")
    me = members("me")
    SocialAccount.objects.create(user=me, provider="slack", uid="TOURS_UME", extra_data={})
    client.force_login(me)
    page = client.get(reverse("places-tracking")).content.decode()
    assert "linked to Slack" not in page and "different workspace" not in page
    assert User.objects.get(pk=me.pk).slack_user_id == "UME"
    them = members("them")
    SocialAccount.objects.create(user=them, provider="slack", uid="TELSE_UTHEM", extra_data={})
    client.force_login(them)
    assert "different workspace" in client.get(reverse("places-tracking")).content.decode()


def test_notices(members, client):
    me = members("me", callsign="K4ME")
    client.force_login(me)
    assert client.get("/alerts/notices/").json()["off"]
    assert "notices.js" not in client.get("/").content.decode()
    User.objects.filter(pk=me.pk).update(toast_my_alerts=True, toast_aprs=True)
    tracked(me, IN)
    alert = make_alert("Tornado Warning", "A")
    heard = {"kind": "message", "first_heard": NOW, "last_heard": NOW}
    got = AprsMessage.objects.create(monitor_id=1, source="W1AW", addressee="K4ME",
                                     text="Hello", to_user=me, **heard)  # fmt: skip
    AprsMessage.objects.create(monitor_id=2, source="K4ME", addressee="W1AW", text="Mine",
                               from_user=me, **heard)  # fmt: skip
    items = client.get("/alerts/notices/").json()["items"]
    assert [i["id"] for i in items] == [
        f"alert-{alert.pk}",
        f"aprs-{got.pk}",
    ]
    later = (NOW + timedelta(minutes=1)).isoformat()
    items = client.get("/alerts/notices/", {"since": later}).json()["items"]
    assert [i["kind"] for i in items] == ["alert"]  # the message was before then


def test_place_list_include_in_alerts(members, client):
    me = members("me")
    lst = place_list("Mine", [], owner=me, in_alerts=False)
    client.force_login(me)
    client.post(f"/places/{lst.pk}/", {"action": "save", "name": "Mine", "color": lst.color,
                                       "in_alerts": "on"})  # fmt: skip
    lst.refresh_from_db()
    assert lst.in_alerts


@pytest.mark.urls("spotter.urls_admin")
def test_admin_pages_with_notices_on(admin_client, admin_user):
    """The notices URL is public-site only: admin pages must still render (no 500)."""
    User.objects.filter(pk=admin_user.pk).update(toast_my_alerts=True, toast_aprs=True)
    page = admin_client.get(reverse("console:streams"))
    assert page.status_code == 200 and b"notices.js" not in page.content


def test_old_license_addresses_redirect(client):
    response = client.get("/stats/licences/?tab=x")
    assert response.status_code == 301 and response["Location"] == "/stats/licenses/?tab=x"
    assert client.get("/stats/licences.csv")["Location"] == "/stats/licenses.csv"
