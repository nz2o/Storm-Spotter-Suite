"""The site's own data as GR placefiles (FR-79): one file per topic, private links."""

import io

import pytest
from django.contrib.gis.geos import Point
from PIL import Image

from apps.nets import service
from apps.nets.models import Repeater
from apps.placefiles import config, feeds
from apps.placefiles.models import FeedKey
from apps.placefiles.parse import parse

from .test_nets import make_report, office, person, start  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture
def data(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    station = service.check_in(net, ncs, "KD4ABC", kind="mobile", lat=33.3, lon=-86.8)
    service.check_in(net, ncs, "N4XYZ")  # no location: not drawn
    service.add_note(net, ncs, "N4XYZ", 'Shelter "open"', traffic=True, to="W4EOC",
                     lat=33.4, lon=-86.7)  # fmt: skip
    make_report(location_text="Hwy 31 & Main")
    make_report(location_text="Test only", is_test=True)
    Repeater.objects.create(
        callsign="W4SHL", frequency_mhz="146.8800", offset_khz=-600, tone_type="ctcss",
        tone="88.5", location=Point(-86.79, 33.34, srid=4326), city="Pelham", state="AL",
    )  # fmt: skip
    Repeater.objects.create(callsign="W4NOP", frequency_mhz="147.0000")  # no location
    return net, ncs, station


def link(client, user):
    client.force_login(user)
    client.post("/accounts/placefiles/links/", {"action": "new"})
    client.logout()
    return FeedKey.objects.get(user=user).key


def get(client, url):
    response = client.get(url)
    assert response.status_code == 200, url
    text = response.content.decode()
    parsed = parse(text)
    assert parsed["skipped"] == 0, text  # every line is valid placefile
    return text, parsed


def test_each_topic_is_its_own_placefile(client, data):
    _, ncs, _ = data
    key = link(client, ncs)
    text, parsed = get(client, f"/gr/{key}/reports.txt")
    assert parsed["title"] == "Storm Spotter Suite: Storm reports"
    assert "Hwy 31 & Main" in text and "Test only" not in text  # test reports left out
    assert "Spotter report (unofficial)" in text and "W4SHL" not in text
    icons = [i for i in parsed["items"] if i["type"] == "icon"]
    assert len(icons) == 1 and "/gr/icons/reports.png?v=" in text
    text, parsed = get(client, f"/gr/{key}/repeaters.txt")
    assert "W4SHL" in text and "146.8800" in text and "W4NOP" not in text and "KD4ABC" not in text
    assert any(i["type"] == "text" and i.get("object") for i in parsed["items"])  # its label
    text, parsed = get(client, f"/gr/{key}/stations.txt")
    assert "KD4ABC (Mobile)" in text and "Net: Test net" in text and "N4XYZ" not in text
    assert "Hwy 31" not in text
    text, parsed = get(client, f"/gr/{key}/notes.txt")
    assert "Traffic: N4XYZ -> W4EOC" in text and "Shelter 'open'" in text
    assert "KD4ABC" not in text


def test_icon_sheets(client):
    reports = feeds.icon_count("reports")
    for topic, cells in (("reports", reports), ("stations", 3), ("notes", 2), ("repeaters", 1)):
        response = client.get(f"/gr/icons/{topic}.png")
        assert response.status_code == 200 and response["Content-Type"] == "image/png"
        assert Image.open(io.BytesIO(response.content)).size == (22 * cells, 22)
    assert client.get("/gr/icons/other.png").status_code == 404


def test_links_need_a_valid_key_of_an_approved_active_person(client, data):
    _, ncs, _ = data
    assert client.get("/gr/not-a-real-key-not-a-real-key-123/stations.txt").status_code == 404
    key = link(client, ncs)
    ncs.is_active = False  # suspended / deactivated
    ncs.save(update_fields=["is_active"])
    assert client.get(f"/gr/{key}/stations.txt").status_code == 404
    ncs.is_active = True
    ncs.approval_status = "pending"
    ncs.save(update_fields=["is_active", "approval_status"])
    assert client.get(f"/gr/{key}/stations.txt").status_code == 404


def test_new_links_replace_old_and_can_be_turned_off(client, data):
    _, ncs, _ = data
    old = link(client, ncs)
    new = link(client, ncs)
    assert old != new
    assert client.get(f"/gr/{old}/reports.txt").status_code == 404
    assert client.get(f"/gr/{new}/reports.txt").status_code == 200
    assert FeedKey.objects.get(user=ncs).last_used_at is not None
    client.force_login(ncs)
    page = client.get("/places/gr/").content.decode()
    assert "Placefiles for GR2Analyst" in page and f"/gr/{new}/stations.txt" in page
    client.post("/accounts/placefiles/links/", {"action": "delete"})
    assert not FeedKey.objects.filter(user=ncs).exists()
    assert "Make my placefile links" in client.get("/places/gr/").content.decode()


def test_plain_links_only_when_open_and_never_for_people(client, data):
    assert client.get("/gr/reports.txt").status_code == 404  # default: private links only
    config.save(feed_access="open")
    get(client, "/gr/reports.txt")
    get(client, "/gr/repeaters.txt")
    assert client.get("/gr/stations.txt").status_code == 404
    assert client.get("/gr/notes.txt").status_code == 404


def test_topics_can_be_turned_off(client, data):
    _, ncs, _ = data
    key = link(client, ncs)
    config.save(feeds=["reports"])
    assert client.get(f"/gr/{key}/reports.txt").status_code == 200
    assert client.get(f"/gr/{key}/stations.txt").status_code == 404
    client.force_login(ncs)
    page = client.get("/places/gr/").content.decode()
    assert f"/gr/{key}/reports.txt" in page and f"/gr/{key}/stations.txt" not in page


def test_report_hours(client, data):
    from datetime import timedelta

    from django.utils import timezone

    _, ncs, _ = data
    make_report(location_text="Earlier today", observed_at=timezone.now() - timedelta(hours=5))
    key = link(client, ncs)
    text, _ = get(client, f"/gr/{key}/reports.txt")
    assert "Earlier today" not in text  # default: the last 3 hours
    text, _ = get(client, f"/gr/{key}/reports.txt?hours=6")
    assert "Earlier today" in text


def test_removed_account_loses_its_link(data, admin_user):
    from apps.accounts import removal

    _, ncs, _ = data
    FeedKey.objects.create(user=ncs, key="a" * 43)
    removal.remove_user(ncs, admin_user, "other", "anonymize", note="Asked to leave")
    assert not FeedKey.objects.filter(user=ncs).exists()


@pytest.mark.urls("spotter.urls_admin")
def test_config_tab(client, admin_user, settings):
    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    page = client.get("/config/gr-streams/").content.decode()
    assert "GR Placefile Streams" in page and 'name="feed_stations"' in page
    assert 'href="/config/gr-streams/"' in page  # its own page, in the Map group
    assert '<details class="navgroup on">' in page and "<summary>Map</summary>" in page
    polling = client.get("/config/polling/").content.decode()
    assert 'name="feed_stations"' not in polling  # no longer under Polling → Placefiles
    client.post(
        "/config/gr-streams/",
        {"feed_reports": "on", "feed_notes": "on", "feed_access": "open", "feed_hours": "6",
         "feed_refresh": "9"},
    )  # fmt: skip
    saved = config.get()
    assert saved["feeds"] == ["reports", "notes"] and saved["feed_access"] == "open"
    assert (saved["feed_hours"], saved["feed_refresh"]) == (6, 60)  # 9 s isn't a choice
    page = client.get("/config/gr-streams/").content.decode()
    assert "/gr/reports.txt" in page and "/gr/repeaters.txt" in page


def test_place_lists_feed(client, data):
    from apps.placefiles import lists

    from .test_place_lists import POINT, SQUARE, admin, png

    _, ncs, _ = data
    icon = lists.add_icon(ncs, png())
    mine = lists.create_list(ncs, "Family", "#f87171")
    lists.save_item(mine, ncs, {"name": "Mom's", "comments": 'Key "under" mat',
                                "emoji": "🏠", "geometry": POINT})  # fmt: skip
    lists.save_item(mine, ncs, {"name": "Shelter", "icon": icon.pk, "geometry": SQUARE})
    other = person("sam", "KD4SAM")
    secret = lists.create_list(other, "Sam's secret")
    lists.save_item(secret, other, {"name": "Hidden", "geometry": POINT})
    shared = lists.create_list(other, "County shelters")
    lists.save_item(shared, other, {"name": "Gym", "geometry": POINT})
    lists.request_public(shared, other)
    lists.approve(shared, admin())
    key = link(client, ncs)
    text, parsed = get(client, f"/gr/{key}/places.txt")
    assert "Mom's" in text and "Key 'under' mat" in text and "Shelter" in text
    assert "Gym" in text and "Hidden" not in text and "🏠" not in text
    assert ", 248, 113, 113, 50" in text  # the area's fill, comma-separated
    polygon = next(i for i in parsed["items"] if i["type"] == "polygon")
    assert polygon["color"][:3] == [248, 113, 113]
    kinds = {i["type"] for i in parsed["items"]}
    assert {"icon", "polygon", "line", "text"} <= kinds
    assert f"/gr/{key}/icons/places.png?v=" in text
    sheet = client.get(f"/gr/{key}/icons/places.png")
    assert sheet.status_code == 200
    assert Image.open(io.BytesIO(sheet.content)).size == (28 * (8 + 1), 28)
    assert client.get("/gr/not-a-real-key-not-a-real-key-123/icons/places.png").status_code == 404
    # One list only
    text, _ = get(client, f"/gr/{key}/places.txt?list={shared.pk}")
    assert (
        "Gym" in text
        and "Mom's" not in text
        and "Title: Storm Spotter Suite: County shelters" in text
    )
    text, _ = get(client, f"/gr/{key}/places.txt?list={secret.pk}")
    assert "Hidden" not in text
    # The per-list links on Places → Placefiles for GR2Analyst
    client.force_login(ncs)
    page = client.get("/places/gr/").content.decode()
    assert f"/gr/{key}/places.txt?list={mine.pk}" in page and "County shelters" in page
    assert "Sam&#x27;s secret" not in page and "Sam's secret" not in page


def test_new_topic_starts_on_for_saved_settings(client):
    from apps.core.models import SiteSetting

    SiteSetting.objects.update_or_create(
        key=config.KEY, defaults={"value": {"feeds": ["reports", "stations"]}}
    )
    assert config.get()["feeds"] == ["reports", "stations", "places", "organizations",
                                     "districts", "counties", "people"]  # fmt: skip
    config.save(feeds=["reports"], feeds_seen=[c for c, _, _ in config.FEED_TOPICS])
    assert config.get()["feeds"] == ["reports"]  # turned off on purpose stays off
