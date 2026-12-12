"""Placefiles (FR-149): parsing, uploads and URL fetching, access, the map data, Config and
Slack maps."""

import io
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.gis.geos import MultiPolygon, Point
from PIL import Image

from apps.core import safe_fetch
from apps.placefiles import config, draw, service
from apps.placefiles.models import Placefile
from apps.placefiles.parse import parse

pytestmark = pytest.mark.django_db

SAMPLE = """\
; A test placefile using every statement
Title: Test Landmarks
RefreshSeconds: 60
Threshold: 200
Color: 255 0 0
IconFile: 1, 20, 20, 10, 10, "icons.png"
Font: 1, 14, 1, "Arial"
Icon: 33.50, -86.80, 45, 1, 3, "Spotter KD4PAT\\nHeading NE"
Text: 33.52, -86.81, 1, "Birmingham, AL", "Hover, with commas"
Color: 0 255 0 128
Line: 3, 0, "Interstate 65"
33.40, -86.80
33.50, -86.81
33.60, -86.82
End:
Polygon:
33.0, -87.0, 0, 0, 255, 100
33.0, -86.0
34.0, -86.0
33.0, -87.0
End
Triangles:
33.1, -86.5, 255, 0, 0
33.2, -86.4, 0, 255, 0
33.1, -86.3, 0, 0, 255, 200
End:
Threshold: 30
Object: 33.45, -86.79
Icon: 0, 12, 0, 1, 1, "Offset icon"
Text: 0, -14, 1, "Label"
End:
Image: radar.png
33.0, -87.0, 0, 0
34.0, -87.0, 0, 1
34.0, -86.0, 1, 1
End:
TimeRange: 2026-12-07T00:00:00Z 2026-12-07T01:00:00Z
Place: 33.30, -86.70, Old style place
this line makes no sense
Icon: 95, -86.8, 0, 1, 1
"""


def sheet_png(cells=4, size=20):
    """An icon sheet of `cells` icons in a row; cell n is red with n*40 green, black border."""
    image = Image.new("RGB", (size * cells, size), (0, 0, 0))
    for n in range(cells):
        image.paste((255, n * 40, 0), (n * size + 2, 2, n * size + size - 2, size - 2))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


# --- parser ---------------------------------------------------------------------------------


def test_parses_every_statement():
    out = parse(SAMPLE)
    assert out["title"] == "Test Landmarks" and out["refresh"] == 60
    assert out["iconfiles"]["1"] == {"w": 20, "h": 20, "hx": 10, "hy": 10, "file": "icons.png"}
    assert out["fonts"]["1"] == {"px": 14, "bold": True, "italic": False, "face": "Arial"}
    assert set(out["assets"]) == {"icons.png", "radar.png"}
    kinds = [i["type"] for i in out["items"]]
    assert kinds == [
        "icon", "text", "line", "polygon", "triangles", "icon", "text", "image", "place",
    ]  # fmt: skip
    icon, text, line, polygon, triangles, oicon, otext, image, place = out["items"]
    assert icon["at"] == [33.5, -86.8] and icon["angle"] == 45 and icon["icon"] == 3
    assert icon["hover"] == "Spotter KD4PAT\nHeading NE"
    assert icon["threshold"] == 200 and icon["color"] == [255, 0, 0, 255]
    assert text["text"] == "Birmingham, AL" and text["hover"] == "Hover, with commas"
    assert line["width"] == 3 and line["hover"] == "Interstate 65" and len(line["points"]) == 3
    assert line["color"] == [0, 255, 0, 128]  # Color carries forward
    assert polygon["contours"][0][0] == polygon["contours"][0][-1]  # closed
    assert polygon["color"] == [0, 0, 255, 100]  # its first point's colour
    assert triangles["colors"][2] == [0, 0, 255, 200]
    assert oicon["object"] == [33.45, -86.79] and oicon["at"] == [0, 12]  # pixel offsets
    assert otext["at"] == [0, -14] and oicon["threshold"] == 30
    assert image["file"] == "radar.png" and image["tex"][1] == [0, 1]
    assert "object" not in image  # the Object ended
    assert place["text"] == "Old style place"
    assert place["time"] == ["2026-12-07T00:00:00+00:00", "2026-12-07T01:00:00+00:00"]
    assert out["skipped"] == 2  # the nonsense line and the icon off the map


def test_spotter_network_style_feed():
    feed = (
        "Refresh: 1\r\nThreshold: 999\r\nTitle: SpotterNetwork Positions\r\n"
        'Iconfile: 1, 22, 22, 11, 11, "http://www.spotternetwork.org/icon/spotternet.png"\r\n'
        'Font: 1, 11, 1, "Courier New"\r\n'
        "Object: 33.5,-86.8\r\nThreshold: 999\r\n"
        'Icon: 0,0,000,1,2,"Reported By: KD4PAT\\nStationary\\n12:01:00 UTC"\r\nEnd:\r\n'
    )
    out = parse(feed)
    assert out["title"] == "SpotterNetwork Positions" and out["refresh"] == 60
    assert out["assets"] == ["http://www.spotternetwork.org/icon/spotternet.png"]
    (icon,) = out["items"]
    assert icon["object"] == [33.5, -86.8] and icon["hover"].startswith("Reported By: KD4PAT\n")


def test_limits():
    from apps.placefiles import parse as parse_mod

    with pytest.raises(parse_mod.PlacefileError):
        parse("x" * (parse_mod.MAX_BYTES + 1))
    many = "\n".join(f"Place: 33.{i % 9}, -86.5, p{i}" for i in range(20))
    original = parse_mod.MAX_ITEMS
    parse_mod.MAX_ITEMS = 5
    try:
        out = parse(many)
    finally:
        parse_mod.MAX_ITEMS = original
    assert len(out["items"]) == 5 and out["truncated"]


# --- uploads --------------------------------------------------------------------------------


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user("pat", "pat@example.org", "x")


@pytest.fixture
def other(django_user_model):
    return django_user_model.objects.create_user("lee", "lee@example.org", "x")


def test_user_upload_matches_files_and_never_fetches(user, monkeypatch):
    monkeypatch.setattr(safe_fetch, "get", lambda *a, **k: pytest.fail("fetched!"))
    text = SAMPLE.replace('"icons.png"', '"C:\\GR\\Icons\\Icons.PNG"') + (
        'IconFile: 2, 10, 10, 5, 5, "https://example.org/remote.png"\n'
    )
    placefile, problems = service.create_upload(
        user, "", text, {"icons.png": sheet_png(), "radar.png": b"not an image"}
    )
    assert placefile.name == "Test Landmarks" and placefile.refresh_seconds == 60
    assert problems == ["radar.png: Not an image that can be read."]
    asset = placefile.assets.get()
    assert asset.name == "C:\\GR\\Icons\\Icons.PNG" and (asset.width, asset.height) == (80, 20)
    png = Image.open(io.BytesIO(bytes(asset.data)))
    assert png.getpixel((0, 0))[3] == 0 and png.getpixel((5, 5))[3] == 255  # black = clear
    assert set(service.missing_assets(placefile)) == {"radar.png", "https://example.org/remote.png"}


def test_user_limit_and_no_url_placefiles(user):
    config.save(user_max=1)
    service.create_upload(user, "One", "Place: 33, -86, x")
    with pytest.raises(service.PlacefileProblem, match="up to 1"):
        service.create_upload(user, "Two", "Place: 33, -86, x")
    from django.db import IntegrityError

    with pytest.raises(IntegrityError):  # only site-wide placefiles may be URLs
        Placefile.objects.create(owner=user, name="u", kind="url", url="https://x.example/p")


# --- URL placefiles -------------------------------------------------------------------------


def test_fetch_url_placefile_with_assets(monkeypatch):
    calls = []

    def fake_get(url, max_bytes, agent, allow_private=False, hops=3, accept="*/*"):
        calls.append((url, allow_private))
        if url.endswith("icons.png"):
            return sheet_png(), url, "image/png"
        if url.endswith("radar.png"):
            raise safe_fetch.FetchError("The server answered HTTP 404.")
        return SAMPLE.encode(), "https://feeds.example/pf/test.txt", "text/plain"

    monkeypatch.setattr(safe_fetch, "get", fake_get)
    placefile = Placefile.objects.create(
        name="", kind="url", url="https://feeds.example/pf/test.txt?key=1"
    )
    assert service.fetch(placefile)
    placefile.refresh_from_db()
    assert placefile.name == "Test Landmarks" and placefile.item_count == 9
    assert calls[0][0].startswith("https://feeds.example/pf/test.txt?key=1&version=1.2&lat=")
    assert calls[1][0] == "https://feeds.example/pf/icons.png"  # relative to the placefile
    assert "radar.png: The server answered HTTP 404." in placefile.fetch_error
    assert placefile.assets.count() == 1 and placefile.refresh_seconds == 60

    # A failed fetch keeps the last good copy.
    monkeypatch.setattr(
        safe_fetch, "get", lambda *a, **k: (_ for _ in ()).throw(safe_fetch.FetchError("down"))
    )
    assert not service.fetch(placefile)
    placefile.refresh_from_db()
    assert placefile.item_count == 9 and placefile.fetch_error == "down"


def test_refresh_due_only_fetches_due_ones_someone_wants(monkeypatch):
    from apps.placefiles import demand

    fetched = []
    monkeypatch.setattr(service, "fetch", lambda p, now=None: fetched.append(p.pk) or True)
    monkeypatch.setattr(demand, "wanted", lambda pk: True)
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    due = Placefile.objects.create(
        name="due", kind="url", url="https://a.example/p", refresh_seconds=60,
        attempted_at=now - timedelta(seconds=61),
    )  # fmt: skip
    Placefile.objects.create(
        name="fresh", kind="url", url="https://a.example/q", refresh_seconds=300,
        attempted_at=now - timedelta(seconds=10),
    )  # fmt: skip
    new = Placefile.objects.create(name="new", kind="url", url="https://a.example/r")
    Placefile.objects.create(name="off", kind="url", url="https://a.example/s", is_enabled=False)
    assert service.refresh_due(now) == 2 and set(fetched) == {due.pk, new.pk}

    # Nobody has them on: not polled, except one drawn on Slack maps.
    fetched.clear()
    monkeypatch.setattr(demand, "wanted", lambda pk: False)
    Placefile.objects.filter(pk=due.pk).update(on_slack=True)
    assert service.refresh_due(now) == 1 and fetched == [due.pk]


def test_viewing_an_idle_placefile_starts_a_fetch(client, monkeypatch):
    from apps.placefiles import demand, tasks

    marks, queued = [], []
    monkeypatch.setattr(demand, "mark", lambda pk, refresh: marks.append(pk))
    monkeypatch.setattr(demand, "claim_fetch", lambda pk: True)
    monkeypatch.setattr(tasks.fetch_placefile, "delay", lambda pk: queued.append(pk))
    placefile = Placefile.objects.create(
        name="Idle", kind="url", url="https://a.example/p", refresh_seconds=60,
        parsed={"items": []}, fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        attempted_at=datetime(2026, 1, 1, tzinfo=UTC),
    )  # fmt: skip
    response = client.get(f"/map/placefiles/{placefile.pk}.json")
    assert marks == [placefile.pk] and queued == [placefile.pk]
    assert response["X-Refresh-Soon"] == "5"  # the map asks again in a few seconds
    Placefile.objects.filter(pk=placefile.pk).update(attempted_at=datetime.now(UTC))
    response = client.get(f"/map/placefiles/{placefile.pk}.json")
    assert queued == [placefile.pk] and "X-Refresh-Soon" not in response  # fresh: no fetch


def test_loop_shows_its_newest_frame():
    from apps.placefiles.parse import current_items

    text = "Title: loop\n"
    for minute in (0, 2, 4):
        text += f"TimeRange: 2026-12-07T03:0{minute}:00Z 2026-12-07T03:0{minute + 2}:00Z\n"
        text += f"Place: 33.{minute}, -86.5, frame {minute}\n"
    text += "TimeRange: 2026-12-07T03:30:00Z 2026-12-07T03:32:00Z\nPlace: 34, -86, future\n"
    items = parse(text)["items"]
    # Ten minutes after the last frame closed: still its newest started frame.
    shown, frame = current_items(items, datetime(2026, 12, 7, 3, 16, tzinfo=UTC))
    assert [i["text"] for i in shown] == ["frame 4"] and frame.minute == 4
    shown, _ = current_items(items, datetime(2026, 12, 7, 3, 3, tzinfo=UTC))
    assert [i["text"] for i in shown] == ["frame 2"]
    untimed = parse("Place: 33, -86, always")["items"]
    assert current_items(untimed, datetime(2026, 12, 7, tzinfo=UTC)) == (untimed, None)


def test_size_limit_is_a_setting(user):
    big = "Place: 33, -86, x\n" * 200_000  # ~3.4 MB
    config.save(max_mb=2)
    with pytest.raises(service.PlacefileProblem, match="larger than 2 MB"):
        service.create_upload(user, "big", big)
    config.save(max_mb=10)
    placefile, _ = service.create_upload(user, "big", big)
    assert placefile.item_count == 50_000 and placefile.parsed["truncated"]


def test_safe_fetch_refuses_private_addresses(monkeypatch):
    def resolve(host, port, type=0):  # noqa: A002
        return [(2, 1, 6, "", ("10.1.2.3" if host == "lan.example" else "93.184.216.34", port))]

    monkeypatch.setattr(safe_fetch.socket, "getaddrinfo", resolve)
    with pytest.raises(safe_fetch.FetchError, match="public internet"):
        safe_fetch.check_url("http://lan.example/pf.txt")
    safe_fetch.check_url("http://lan.example/pf.txt", allow_private=True)
    with pytest.raises(safe_fetch.FetchError, match="standard web ports"):
        safe_fetch.check_url("http://web.example:8080/pf.txt")
    with pytest.raises(safe_fetch.FetchError, match="http"):
        safe_fetch.check_url("file:///etc/passwd")
    with pytest.raises(safe_fetch.FetchError, match="user name"):
        safe_fetch.check_url("https://me:pw@web.example/pf.txt")


# --- access and map data --------------------------------------------------------------------


def test_who_sees_what_and_the_map_data(client, user, other):
    site, _ = service.create_upload(None, "Site", SAMPLE, {"icons.png": sheet_png()})
    hidden = Placefile.objects.create(name="Hidden", kind="upload", is_enabled=False)
    mine, _ = service.create_upload(user, "Mine", "Place: 33, -86, home")
    client.force_login(other)
    listing = client.get("/map/placefiles/").json()["placefiles"]
    assert [p["name"] for p in listing] == ["Site"]
    assert client.get(f"/map/placefiles/{mine.pk}.json").status_code == 404  # not theirs
    assert client.get(f"/map/placefiles/{hidden.pk}.json").status_code == 404
    client.force_login(user)
    assert {p["name"] for p in client.get("/map/placefiles/").json()["placefiles"]} == {
        "Site", "Mine",
    }  # fmt: skip
    response = client.get(f"/map/placefiles/{site.pk}.json")
    data = response.json()
    assert len(data["items"]) == 9 and data["iconfiles"]["1"]["available"]
    assert data["iconUrl"] == f"/map/placefiles/{site.pk}/icon/0/0.png"
    again = client.get(f"/map/placefiles/{site.pk}.json", HTTP_IF_NONE_MATCH=response["ETag"])
    assert again.status_code == 304
    # Icon 3 is the third cell of the sheet.
    icon = Image.open(io.BytesIO(client.get(f"/map/placefiles/{site.pk}/icon/1/3.png").content))
    assert icon.size == (20, 20) and icon.getpixel((10, 10))[:3] == (255, 80, 0)
    assert client.get(f"/map/placefiles/{site.pk}/icon/1/9.png").status_code == 404
    home = client.get("/").content.decode()
    assert "placefiles.js" in home and "#my-placefiles" in home


def test_profile_upload_and_remove(client, user):
    from django.core.files.uploadedfile import SimpleUploadedFile

    client.force_login(user)
    response = client.post(
        "/accounts/placefiles/",
        {
            "placefile": SimpleUploadedFile("landmarks.txt", SAMPLE.encode(), "text/plain"),
            "assets": [SimpleUploadedFile("icons.png", sheet_png(), "image/png")],
        },
    )
    assert response.status_code == 302 and response["Location"].endswith("#my-placefiles")
    placefile = Placefile.objects.get(owner=user)
    assert placefile.item_count == 9 and placefile.assets.count() == 1
    page = client.get("/accounts/profile/").content.decode()
    assert "My placefiles" in page and "Test Landmarks" in page and "radar.png" in page
    client.post(f"/accounts/placefiles/{placefile.pk}/", {"action": "delete"})
    assert not Placefile.objects.filter(owner=user).exists()


# --- Config → Placefiles --------------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_config_page(client, admin_user, settings, monkeypatch):
    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    monkeypatch.setattr(
        safe_fetch, "get", lambda *a, **k: (SAMPLE.encode(), "https://f.example/p.txt", "")
    )
    response = client.post(
        "/config/placefiles/add/",
        {"kind": "url", "url": "https://f.example/p.txt", "is_enabled": "on", "on_slack": "on"},
    )
    assert response.status_code == 302
    placefile = Placefile.objects.get()
    assert placefile.on_slack and placefile.item_count == 9 and placefile.owner is None
    # The old address leads to the Placefiles section of Config → Polling.
    old = client.get("/config/placefiles/")
    assert old["Location"] == "/config/polling/?placefiles=open#placefiles"
    assert response["Location"].startswith("/config/polling/?placefiles=open#pf-")
    page = client.get("/config/polling/?placefiles=open").content.decode()
    assert 'id="placefiles" open' in page
    assert "Test Landmarks" in page and "icons.png" in page  # its icon sheet isn't there
    client.post(
        f"/config/placefiles/{placefile.pk}/",
        {"action": "save", "name": "Renamed", "refresh": "120", "is_enabled": "on"},
    )
    placefile.refresh_from_db()
    assert placefile.name == "Renamed" and placefile.refresh_seconds == 120
    assert placefile.refresh_override and not placefile.on_slack
    client.post(
        "/config/placefiles/settings/",
        {
            "allow_private": "on",
            "user_max": "3",
            "max_mb": "20",
            "feed_reports": "on",
            "feed_notes": "on",
            "feed_access": "open",
            "feed_hours": "6",
            "feed_refresh": "9",
        },
    )
    assert config.get() == {
        "allow_private": True,
        "user_max": 3,
        "max_mb": 20,
        "feeds": ["reports", "notes"],
        "feed_access": "open",
        "feed_hours": 6,
        "feed_refresh": 60,  # 9 s isn't a choice
    }


# --- Slack maps -----------------------------------------------------------------------------


@pytest.fixture
def offline_base(monkeypatch):
    import staticmap

    def grey(self, image):
        image.paste((200, 200, 200), (0, 0, image.size[0], image.size[1]))

    monkeypatch.setattr(staticmap.StaticMap, "_draw_base_layer", grey)


def test_drawn_on_slack_maps(offline_base):
    from apps.slack import maps

    text = (
        "Title: Roads\nColor: 0 0 255\nLine: 6, 0\n33.3, -87.2\n33.8, -86.4\nEnd:\n"
        "Threshold: 1\nLine: 6, 0\n33.3, -86.4\n33.8, -87.2\nEnd:\n"  # hidden: zoomed out
    )
    placefile, _ = service.create_upload(None, "Roads", text)
    placefile.on_slack = True
    placefile.save()
    assert [p.name for p in draw.slack_placefiles()] == ["Roads"]
    area = MultiPolygon(Point(-86.8, 33.55, srid=4326).buffer(0.3), srid=4326)
    png = maps.render_alert_png(area, "Special Weather Statement", False, None,
                                placefiles=draw.slack_placefiles())  # fmt: skip
    image = Image.open(io.BytesIO(png)).convert("RGB")
    import numpy as np

    px = np.asarray(image)
    blue = int(((px[:, :, 2] > 200) & (px[:, :, 0] < 60) & (px[:, :, 1] < 60)).sum())
    assert blue > 200  # the road is drawn
    # The caption names it.
    row = [image.getpixel((x, image.height - 20)) for x in range(10, 120)]
    assert sum(1 for p in row if max(p) < 120) > 20  # the dark caption box


def test_a_web_page_instead_of_a_placefile_is_reported(monkeypatch):
    page = (
        b'This product is intended to be viewed in <a href="http://www.grlevelx.com/">'
        b"Gibson Ridge Software</a> (GR2Analyst or GRLevel3).<br />"
    )
    monkeypatch.setattr(
        safe_fetch, "get", lambda *a, **k: (page, "https://pf.example/x.php", "text/html")
    )
    placefile = Placefile.objects.create(name="x", kind="url", url="https://pf.example/x.php")
    assert not service.fetch(placefile)
    placefile.refresh_from_db()
    assert placefile.fetch_error.startswith("The server sent a web page, not a placefile")
    assert "intended to be viewed in Gibson Ridge Software" in placefile.fetch_error
    # A real placefile served as text/html is still read.
    good = b"Title: ok\nPlace: 33, -86, x\n"
    monkeypatch.setattr(
        safe_fetch, "get", lambda *a, **k: (good, "https://pf.example/x.php", "text/html")
    )
    assert service.fetch(placefile)
