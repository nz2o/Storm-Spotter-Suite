"""Place lists (FR-90, FR-91, FR-181, FR-182; owner request 2026-12-16)."""

import io
import json

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.aprs import messages as aprs_messages
from apps.placefiles import config, lists
from apps.placefiles.lists import ListProblem
from apps.placefiles.models import PlaceIcon, PlaceItem, PlaceList

from .test_aprs_messages import FakeBot
from .test_nets import person

pytestmark = pytest.mark.django_db

POINT = {"type": "Point", "coordinates": [-86.8, 33.5]}
SQUARE = {"type": "Polygon", "coordinates": [[[-87, 33], [-86, 33], [-86, 34], [-87, 34]]]}


def png(size=(100, 80), color=(200, 30, 30, 255)):
    out = io.BytesIO()
    Image.new("RGBA", size, color).save(out, format="PNG")
    return SimpleUploadedFile("siren.png", out.getvalue(), content_type="image/png")


def admin():
    boss = person("boss", "K4BOS")
    boss.groups.add(Group.objects.get(name="administrator"))
    boss.is_staff = True
    boss.save()
    return boss


def make(owner, name="Family", items=()):
    lst = lists.create_list(owner, name, "#34d399")
    for data in items:
        lists.save_item(lst, owner, data)
    return lst


# --- checks --------------------------------------------------------------------------------


def test_emoji_check():
    assert lists.clean_emoji("🏠") == "🏠"
    assert lists.clean_emoji(" ⚠️ ") == "⚠️"
    assert lists.clean_emoji("👨‍🚒") == "👨‍🚒"
    assert lists.clean_emoji("🇺🇸") == "🇺🇸"
    assert lists.clean_emoji("") == ""
    for bad in ("Home", "a🏠", "1", "<b>", "🏠" * 17):
        with pytest.raises(ListProblem):
            lists.clean_emoji(bad)


def test_geometry_check():
    point = lists.clean_geom(POINT)
    assert point.geom_type == "Point" and point.srid == 4326
    area = lists.clean_geom(SQUARE)  # an open ring is closed
    assert area.geom_type == "Polygon" and area.num_coords == 5
    bowtie = {"type": "Polygon", "coordinates": [[[-87, 33], [-86, 34], [-86, 33], [-87, 34]]]}
    with pytest.raises(ListProblem, match="cross"):
        lists.clean_geom(bowtie)
    for bad in (
        {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
        {"type": "Point", "coordinates": [200, 0]},
        {"type": "Point", "coordinates": ["x"]},
        {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [0, 0]]]},
        None,
    ):
        with pytest.raises(ListProblem):
            lists.clean_geom(bad)
    config.save(area_points_max=100)
    many = [[-87 + i / 1000, 33 + (i % 2) / 1000] for i in range(150)]
    with pytest.raises(ListProblem, match="at most 100 corners"):
        lists.clean_geom({"type": "Polygon", "coordinates": [many]})


def test_limits():
    pat = person("pat", "KD4PAT")
    config.save(list_max=5, list_items_max=50)
    for i in range(5):
        lists.create_list(pat, f"List {i}")
    with pytest.raises(ListProblem, match="most lists"):
        lists.create_list(pat, "One more")
    lst = PlaceList.objects.filter(owner=pat).first()
    for i in range(50):
        lists.save_item(lst, pat, {"name": f"P{i}", "geometry": POINT})
    with pytest.raises(ListProblem, match="at most 50 places"):
        lists.save_item(lst, pat, {"name": "Extra", "geometry": POINT})


def test_icons_resized_deduplicated_and_private():
    pat, sam = person("pat", "KD4PAT"), person("sam", "KD4SAM")
    icon = lists.add_icon(pat, png())
    assert (icon.width, icon.height) == (64, 51) and not icon.is_public
    assert icon.name == "siren"
    assert lists.add_icon(pat, png()) == icon  # the same image again
    assert list(lists.icons_for(pat)) == [icon]
    assert not lists.icons_for(sam).exists()
    big = SimpleUploadedFile("big.png", b"x" * (300 * 1024))
    with pytest.raises(ListProblem, match="256 KB"):
        lists.add_icon(pat, big)
    with pytest.raises(ListProblem):
        lists.add_icon(pat, SimpleUploadedFile("x.png", b"not an image"))
    # sam can't use pat's private icon
    lst = make(sam)
    with pytest.raises(ListProblem, match="isn't available"):
        lists.save_item(lst, sam, {"name": "A", "geometry": POINT, "icon": icon.pk})


def test_item_emoji_or_icon_not_both():
    pat = person("pat", "KD4PAT")
    icon = lists.add_icon(pat, png())
    lst = make(pat)
    item = lists.save_item(lst, pat, {"name": "Mom", "geometry": POINT, "emoji": "❤️",
                                      "icon": icon.pk})  # fmt: skip
    assert item.emoji == "❤️" and item.icon is None
    item = lists.save_item(lst, pat, {"name": "Mom", "icon": icon.pk}, item)
    assert item.icon == icon and item.emoji == "" and item.geom.geom_type == "Point"


# --- who sees what -------------------------------------------------------------------------


def test_visibility(client):
    pat, sam = person("pat", "KD4PAT"), person("sam", "KD4SAM")
    lst = make(pat, items=[{"name": "Mom", "geometry": POINT, "comments": "Back door"}])
    url = reverse("place-list-data", args=[lst.pk])
    assert client.get(url).status_code == 404  # signed out
    client.force_login(sam)
    assert client.get(url).status_code == 404
    assert client.get(reverse("place-list", args=[lst.pk])).status_code == 404
    assert [c["id"] for c in lists.catalog(sam)] == []
    client.force_login(pat)
    r = client.get(url)
    assert r.status_code == 200
    data = r.json()
    assert data["features"][0]["properties"]["comments"] == "Back door"
    assert client.get(url, HTTP_IF_NONE_MATCH=r["ETag"]).status_code == 304
    entry = lists.catalog(pat)[0]
    assert entry["mine"] and not entry["public"] and entry["count"] == 1
    assert lists.catalog(pat) and make(pat, "Empty") not in [c["id"] for c in lists.catalog(pat)]


def test_request_approve_decline(client, monkeypatch, django_capture_on_commit_callbacks):
    pat, sam, boss = person("pat", "KD4PAT"), person("sam", "KD4SAM"), admin()
    icon = lists.add_icon(pat, png())
    lst = make(pat, "Shelters", [{"name": "Church", "geometry": SQUARE, "icon": icon.pk}])
    empty = make(pat, "Nothing")
    with pytest.raises(ListProblem, match="Add some places"):
        lists.request_public(empty, pat)
    with pytest.raises(ListProblem):
        lists.request_public(lst, sam)
    config.save(list_review_channel="C0ADMINS")
    fake = FakeBot()
    monkeypatch.setattr(aprs_messages, "_bot", lambda: fake)
    with django_capture_on_commit_callbacks(execute=True):
        lists.request_public(lst, pat, "For everyone in the county")
    lst.refresh_from_db()
    assert lst.status == "requested" and lst.request_note == "For everyone in the county"
    assert fake.sent and fake.sent[0][0] == "C0ADMINS" and "Shelters" in fake.sent[0][1]
    assert "Church" not in fake.sent[0][1]  # names of places aren't posted
    assert lists.waiting_count() == 1
    lists.decline(lst, boss, "Duplicates the county list")
    lst.refresh_from_db()
    assert lst.status == "private" and lst.review_note == "Duplicates the county list"
    lists.request_public(lst, pat)
    lists.approve(lst, boss, default_on=True)
    lst.refresh_from_db()
    icon.refresh_from_db()
    assert lst.status == "public" and lst.owner is None and lst.submitted_by == pat
    assert lst.default_on and lst.reviewed_by == boss and icon.is_public
    # Everyone sees it now, signed in or not; pat can't edit it any more, administrators can.
    assert lists.visible(sam).filter(pk=lst.pk).exists()
    assert client.get(reverse("place-list-data", args=[lst.pk])).status_code == 200
    assert lists.editable(pat, lst.pk) is None
    assert lists.editable(boss, lst.pk) == lst
    assert sam in [u for u in [sam]] and icon in lists.icons_for(sam)
    lst.is_enabled = False
    lst.save()
    assert not lists.visible(sam).filter(pk=lst.pk).exists()
    lists.return_to_submitter(lst, boss)
    lst.refresh_from_db()
    assert lst.owner == pat and lst.status == "private" and not lst.default_on


def test_withdraw():
    pat = person("pat", "KD4PAT")
    lst = make(pat, items=[{"name": "A", "geometry": POINT}])
    lists.request_public(lst, pat)
    lists.withdraw(lst, pat)
    assert PlaceList.objects.get(pk=lst.pk).status == "private"
    with pytest.raises(ListProblem):
        lists.withdraw(lst, pat)


def test_account_removal_keeps_public_lists():
    from apps.accounts.removal import _sign_in_data

    pat, boss = person("pat", "KD4PAT"), admin()
    mine = make(pat, items=[{"name": "A", "geometry": POINT}])
    shared_icon = lists.add_icon(pat, png())
    private_icon = lists.add_icon(pat, png(color=(0, 0, 255, 255)))
    public = make(pat, "Shared", [{"name": "B", "geometry": POINT, "icon": shared_icon.pk}])
    lists.request_public(public, pat)
    lists.approve(public, boss)
    _sign_in_data(pat)
    assert not PlaceList.objects.filter(pk=mine.pk).exists()
    assert PlaceList.objects.filter(pk=public.pk, status="public").exists()
    assert not PlaceIcon.objects.filter(pk=private_icon.pk).exists()
    shared_icon.refresh_from_db()
    assert shared_icon.owner is None and shared_icon.is_public


# --- pages and endpoints -------------------------------------------------------------------


def test_pages_and_item_api(client):
    pat = person("pat", "KD4PAT")
    client.force_login(pat)
    assert client.get(reverse("place-lists")).status_code == 200
    r = client.post(reverse("place-lists"), {"name": "Family", "color": "#f87171"})
    lst = PlaceList.objects.get(owner=pat)
    assert r.url == reverse("place-list", args=[lst.pk]) and lst.color == "#f87171"
    page = client.get(r.url).content.decode()
    assert "pl-config" in page and "place-lists.js" in page and "basemap-picker.js" in page
    assert "Satellite" in page and "Add a point at an address" in page
    items_url = reverse("place-list-items", args=[lst.pk])
    r = client.post(items_url, json.dumps({"name": "Mom", "comments": "Spare key\nunder mat",
                                            "emoji": "🏠", "geometry": POINT}),
                    content_type="application/json")  # fmt: skip
    assert r.json()["ok"]
    item_id = r.json()["item"]["id"]
    r = client.post(items_url, json.dumps({"name": "", "geometry": POINT}),
                    content_type="application/json")  # fmt: skip
    assert r.status_code == 400 and "can't be empty" in r.json()["error"]
    change = {
        "name": "Mom's",
        "geometry": SQUARE,
        "emoji": "🏠",
        "comments": "Spare key\nunder mat",
    }
    r = client.post(f"{items_url}{item_id}/", json.dumps(change), content_type="application/json")
    assert r.json()["item"]["kind"] == "area"
    # The icon picker: upload, then list.
    r = client.post(reverse("place-icons"), {"icon": png(), "name": "siren"})
    assert r.json()["ok"]
    assert [i["name"] for i in client.get(reverse("place-icons")).json()["icons"]] == ["siren"]
    icon_url = r.json()["icon"]["url"]
    assert client.get(icon_url)["Content-Type"] == "image/png"
    # Download
    r = client.get(reverse("place-list-export", args=[lst.pk]))
    assert "attachment" in r["Content-Disposition"]
    assert json.loads(r.content)["features"][0]["properties"] == {
        "name": "Mom's", "comments": "Spare key\nunder mat", "emoji": "🏠"}  # fmt: skip
    # Someone else: nothing of pat's.
    client.force_login(person("sam", "KD4SAM"))
    assert client.get(icon_url).status_code == 404
    assert client.post(items_url, json.dumps({"name": "X", "geometry": POINT}),
                       content_type="application/json").status_code == 404  # fmt: skip
    assert client.delete(f"{items_url}{item_id}/").status_code == 404
    client.force_login(pat)
    assert client.delete(f"{items_url}{item_id}/").json()["ok"]
    assert not PlaceItem.objects.exists()
    # Ask to make public from the page, then remove the list.
    lists.save_item(lst, pat, {"name": "A", "geometry": POINT})
    client.post(reverse("place-list", args=[lst.pk]), {"action": "request", "note": "pls"})
    assert PlaceList.objects.get(pk=lst.pk).status == "requested"
    client.post(reverse("place-list", args=[lst.pk]), {"action": "delete"})
    assert not PlaceList.objects.exists()


def test_map_config_has_place_lists(client):
    pat = person("pat", "KD4PAT")
    make(pat, items=[{"name": "A", "geometry": POINT}])
    client.force_login(pat)
    page = client.get("/").content.decode()
    assert "place-layers.js" in page and '"placeLists"' in page and "Family" in page


@pytest.mark.urls("spotter.urls_admin")
def test_config_review_and_public_editing(client):
    pat, boss = person("pat", "KD4PAT"), admin()
    lst = make(pat, "Shelters", [{"name": "Church", "geometry": POINT}])
    private = make(pat, "Secret", [{"name": "Hidden", "geometry": POINT}])
    lists.request_public(lst, pat, "for all")
    client.force_login(pat)
    assert client.get("/config/place-lists/").status_code == 302  # not staff
    client.force_login(boss)
    page = client.get("/config/place-lists/").content.decode()
    assert "Shelters" in page and "for all" in page and "Secret" not in page
    assert client.get(f"/config/place-lists/{private.pk}/").status_code == 404
    review = client.get(f"/config/place-lists/{lst.pk}/").content.decode()
    assert "Church" in review and '"readOnly": true' in review
    # Read only while waiting: no edits through the admin editor.
    items_url = f"/config/place-lists/{lst.pk}/items/"
    r = client.post(items_url, json.dumps({"name": "X", "geometry": POINT}),
                    content_type="application/json")  # fmt: skip
    assert r.status_code == 404
    client.post(f"/config/place-lists/{lst.pk}/act/", {"action": "approve", "default_on": "on"})
    lst.refresh_from_db()
    assert lst.status == "public" and lst.default_on
    r = client.post(items_url, json.dumps({"name": "Gym", "geometry": POINT}),
                    content_type="application/json")  # fmt: skip
    assert r.json()["ok"] and lst.items.count() == 2
    client.post(
        f"/config/place-lists/{lst.pk}/act/",
        {"action": "save", "name": "County shelters", "color": "#fbbf24", "sort": "3"},
    )
    lst.refresh_from_db()
    assert lst.name == "County shelters" and not lst.is_enabled and not lst.default_on
    # Site icon library
    client.post("/config/place-lists/icons/add/", {"icon": png(), "name": "Siren"})
    icon = PlaceIcon.objects.get(owner=None)
    assert icon.is_public and icon.name == "Siren"
    assert client.get(f"/config/place-lists/icons/{icon.pk}.png").status_code == 200
    client.post(f"/config/place-lists/icons/{icon.pk}/delete/")
    assert not PlaceIcon.objects.filter(pk=icon.pk).exists()
    client.post("/config/place-lists/settings/", {"list_max": "5", "list_items_max": "100",
                                                  "area_points_max": "250", "icon_max": "10",
                                                  "list_review_channel": "#admins"})  # fmt: skip
    cfg = config.get()
    assert (cfg["list_max"], cfg["list_items_max"], cfg["icon_max"]) == (5, 100, 10)
    assert cfg["list_review_channel"] == "#admins"


def test_places_tab_pages(client):
    pat = person("pat", "KD4PAT")
    assert client.get("/places/home-work/").status_code == 302  # sign in first
    client.force_login(pat)
    for url, marker in (
        ("/places/", "Your lists"),
        ("/places/home-work/", 'id="places-config"'),
        ("/places/tracking/", "Keep my location history for"),
        ("/places/placefiles/", "My placefiles"),
        ("/places/gr/", "Placefiles for GR2Analyst"),
    ):
        page = client.get(url).content.decode()
        assert marker in page, url
        assert 'aria-current="page"' in page and "Home &amp; Work" in page
        assert ">Places</a>" in page  # the top bar's tab, marked on
    config.save(feeds=[], feeds_seen=[c for c, _, _ in config.FEED_TOPICS])
    assert "Placefiles for GR2Analyst" not in client.get("/places/").content.decode()
    profile = client.get("/accounts/profile/").content.decode()
    assert "Keep my location history" not in profile and 'href="/places/"' in profile
