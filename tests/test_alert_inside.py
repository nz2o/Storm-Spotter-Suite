"""Who and what is inside an NWS alert (owner request 2026-12-19): the alert pop-up's table,
the Slack post's list, My Alerts and the Tornado Warning direct message."""

from datetime import timedelta

import pytest
from django.contrib.gis.geos import Point, Polygon
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import SavedPlace, User, UserPresence
from apps.alerts.models import Alert
from apps.aprs import messages as aprs_messages
from apps.placefiles.models import PlaceItem, PlaceList
from apps.slack import blocks
from apps.slack.decide import Action
from apps.uls.models import License
from apps.whereabouts import config, inside, resolve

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
    assert f"<https://sss.example/people/{alice.pk}/|Alice>" in text and "📍 County EOC" in text
    _fallback, out = blocks.alert_message(alert, alert.latest_version, Action.NEW, inside=text)
    assert any("Inside now" in str(b) for b in out)
    _fallback, out = blocks.alert_message(alert, alert.latest_version, Action.CANCELLED,
                                          inside=text)  # fmt: skip
    assert not any("Inside now" in str(b) for b in out)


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
    tracked(me, OUT)
    page = client.get("/alerts/mine/").content.decode()
    assert "No active alerts where you are" in page
    assert "My Alerts" in client.get("/").content.decode()
    client.logout()
    assert client.get("/alerts/mine/").status_code == 204


class FakeBot:
    def __init__(self):
        self.sent = []

    def post(self, channel, text, blocks):
        self.sent.append((channel, text))


def test_tornado_warning_direct_message_once_and_opt_out(members, monkeypatch):
    bot = FakeBot()
    monkeypatch.setattr(aprs_messages, "_bot", lambda: bot)
    inner = members("inner", slack_user_id="UIN")
    tracked(inner, IN)
    off = members("off", slack_user_id="UOFF", tornado_dm=False)
    tracked(off, IN)
    outer = members("outer", slack_user_id="UOUT")
    tracked(outer, OUT)
    unlinked = members("unlinked")
    tracked(unlinked, IN)
    make_alert("Severe Thunderstorm Warning", "S")
    assert inside.tornado_dms() == 0
    make_alert("Tornado Warning", "A")
    assert inside.tornado_dms() == 1
    [(channel, text)] = bot.sent
    assert channel == "UIN" and "inside a Tornado Warning" in text and "take shelter" in text
    assert inside.tornado_dms() == 0  # once per warning
    Alert.objects.update(status="cancelled")
    assert inside.tornado_dms() == 0


def test_tornado_opt_out_setting(members, client):
    me = members("me")
    client.force_login(me)
    assert User.objects.get(pk=me.pk).tornado_dm
    client.post(reverse("account_tracking"), {"alerts_form": "1"})
    assert not User.objects.get(pk=me.pk).tornado_dm


def test_place_list_include_in_alerts(members, client):
    me = members("me")
    lst = place_list("Mine", [], owner=me, in_alerts=False)
    client.force_login(me)
    client.post(f"/places/{lst.pk}/", {"action": "save", "name": "Mine", "color": lst.color,
                                       "in_alerts": "on"})  # fmt: skip
    lst.refresh_from_db()
    assert lst.in_alerts
