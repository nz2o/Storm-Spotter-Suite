"""Storm report photos (FR-56, FR-105, FR-108) and share links (FR-117)."""

import io
import json
from datetime import timedelta

import httpx
import pytest
import respx
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image

from apps.reports import photo_config, photos
from apps.reports.models import ReportEdit, ReportPhoto, ShareLink, SpotterReport

from .test_nets import person
from .test_report_edit import quiet, sent  # noqa: F401  (fixture)
from .test_reports import payload, post, spotter  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


def jpeg(size=(1200, 800), color=(200, 40, 40), exif=None, fmt="JPEG"):
    img = Image.new("RGB", size, color)
    out = io.BytesIO()
    options = {"exif": exif} if exif is not None else {}
    img.save(out, fmt, **options)
    return out.getvalue()


def camera_exif():
    """Orientation 6 (rotate 90° CW to view), a time with offset, and a GPS fix."""
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = "PhoneMaker"  # camera make: must not survive
    sub = exif.get_ifd(0x8769)
    sub[36867] = "2026:12:04 19:31:05"
    sub[36881] = "-06:00"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2] = "N", (33.0, 30.0, 0.0)
    gps[3], gps[4] = "W", (86.0, 48.0, 0.0)
    return exif


def upload(name="storm.jpg", data=None):
    return SimpleUploadedFile(name, data or jpeg(), content_type="image/jpeg")


def send_photo(client, report, key="k1", data=None):
    return client.post(
        f"/reports/{report.public_id}/photos/", {"photo": upload(data=data), "key": key}
    )


def stored(photo, variant="file_name"):
    return photos.storage(photo.storage).open(getattr(photo, variant), "rb").read()


# --- processing --------------------------------------------------------------------------------


def test_processing_strips_metadata_rotates_and_shrinks():
    p = photos.process(jpeg((3000, 2000), exif=camera_exif()), max_px=1600, zone="UTC")
    img = Image.open(io.BytesIO(p.main))
    assert img.size == (1067, 1600)  # turned upright, then shrunk
    assert not img.getexif()  # nothing identifying left in the file
    assert max(Image.open(io.BytesIO(p.thumb)).size) == photos.THUMB_PX
    assert p.taken_at.isoformat() == "2026-12-04T19:31:05-06:00"
    lat, lon = p.taken_location
    assert (round(lat, 2), round(lon, 2)) == (33.5, -86.8)
    assert p.original is None


def test_full_size_and_keep_original():
    data = jpeg((3000, 2000))
    p = photos.process(data, max_px=0, keep_original=True)
    assert Image.open(io.BytesIO(p.main)).size == (3000, 2000)
    assert p.original == data and p.original_type == "image/jpeg"


def test_png_with_transparency_and_bad_files():
    img = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    out = io.BytesIO()
    img.save(out, "PNG")
    assert Image.open(io.BytesIO(photos.process(out.getvalue(), 2560).main)).mode == "RGB"
    with pytest.raises(photos.PhotoError):
        photos.process(b"<svg xmlns='http://www.w3.org/2000/svg'/>", 2560)
    with pytest.raises(photos.PhotoError):
        photos.process(jpeg(fmt="BMP"), 2560)


def test_huge_images_are_refused(monkeypatch):
    monkeypatch.setattr(photos, "MAX_PIXELS", 1000)
    with pytest.raises(photos.PhotoError, match="too large"):
        photos.process(jpeg((100, 100)), 2560)


# --- sending ---------------------------------------------------------------------------------


def test_report_with_links_then_device_uploads(client, spotter):  # noqa: F811
    client.force_login(spotter)
    links = ["https://example.org/a.jpg", "https://example.org/b.jpg"]
    response = post(client, payload(photos={"status": "attached", "urls": links, "files": 2}))
    assert response.status_code == 201
    report = SpotterReport.objects.get()
    assert response.json()["photos_url"] == f"/reports/{report.public_id}/photos/"
    assert report.photo_status == "attached"
    assert [p.link_url for p in report.photos.all()] == links
    assert send_photo(client, report, "a:0").status_code == 201
    assert send_photo(client, report, "a:0").status_code == 201  # a retry: stored once
    assert send_photo(client, report, "a:1").status_code == 201
    uploads = report.photos.filter(kind="upload")
    assert uploads.count() == 2
    photo = uploads.first()
    assert photo.storage == "local" and photo.added_by == spotter
    assert Image.open(io.BytesIO(stored(photo))).format == "JPEG"
    assert photos.summary(report) == "2 photos, 2 links"


def test_upload_rules(client, spotter, settings):  # noqa: F811
    report = sent(client, spotter)
    other = person("other", "KD4OTH")
    client.force_login(other)
    assert send_photo(client, report).status_code == 404  # only the sender
    client.force_login(spotter)
    bad = client.post(
        f"/reports/{report.public_id}/photos/",
        {"photo": SimpleUploadedFile("x.jpg", b"not an image", content_type="image/jpeg")},
    )
    assert bad.status_code == 400 and "isn't an image" in bad.json()["error"]
    photo_config.save(max_photos=1)
    assert send_photo(client, report, "1").status_code == 201
    over = send_photo(client, report, "2")
    assert over.status_code == 400 and "up to 1" in over.json()["error"]
    photo_config.save(max_photos=5, max_mb=5)
    big = send_photo(client, report, "3", data=b"x" * (5 * 1024 * 1024 + 1))
    assert big.status_code == 400 and "over 5 MB" in big.json()["error"]
    # After the hour's grace, only while the report can still be edited.
    SpotterReport.objects.filter(pk=report.pk).update(
        created_at=timezone.now() - timedelta(hours=3)
    )
    report.refresh_from_db()
    closed = send_photo(client, report, "4")
    assert closed.status_code == 403 and closed.json()["code"] == "closed"


def test_link_validation(client, spotter):  # noqa: F811
    client.force_login(spotter)
    bad = post(client, payload(photos={"status": "attached", "urls": ["ftp://x/y.jpg"]}))
    assert bad.status_code == 400 and "photo_urls" in bad.json()["errors"]
    many = [f"https://example.org/{i}.jpg" for i in range(6)]
    assert "photo_urls" in post(client, payload(photos={"urls": many})).json()["errors"]
    answer = post(client, payload(photos={"status": "on_request"}))
    assert answer.status_code == 201
    assert SpotterReport.objects.get().photo_status == "on_request"
    nothing = post(client, payload(photos={"status": "attached"}))
    assert nothing.status_code == 201
    assert SpotterReport.objects.order_by("-pk").first().photo_status == ""


# --- who sees them (FR-105) --------------------------------------------------------------------


def test_photo_access(client, spotter):  # noqa: F811
    photo_config.save(keep_original=True)
    report = sent(client, spotter)
    send_photo(client, report)
    photo = report.photos.get()
    url = f"/photos/{photo.pk}/full/"
    viewer = person("viewer", "KD4VIE")
    client.logout()
    assert client.get(url).status_code == 403  # not signed in
    client.force_login(viewer)
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    assert "private" in response["Cache-Control"]
    assert client.get(f"/photos/{photo.pk}/thumb/").status_code == 200
    assert client.get(f"/photos/{photo.pk}/original/").status_code == 404  # privileged only
    detail = client.get(f"/reports/{report.public_id}/").content.decode()
    assert f"/photos/{photo.pk}/thumb/" in detail and "Share link" in detail
    assert "Taken " not in detail  # the photo's own time/place: privileged only

    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    client.force_login(mod)
    assert client.get(f"/photos/{photo.pk}/original/").status_code == 200
    client.post(f"/photos/{photo.pk}/moderate/hide/", {"reason": "Shows a person"})
    photo.refresh_from_db()
    assert photo.hidden_at and photo.hidden_by == mod
    assert client.get(url).status_code == 200  # moderators still see it
    client.force_login(viewer)
    assert client.get(url).status_code == 404
    assert (
        f"/photos/{photo.pk}/thumb/"
        not in client.get(f"/reports/{report.public_id}/").content.decode()
    )
    assert client.post(f"/photos/{photo.pk}/moderate/unhide/").status_code == 403
    client.force_login(mod)
    client.post(f"/photos/{photo.pk}/moderate/unhide/")
    photo.refresh_from_db()
    assert photo.hidden_at is None


def test_rejected_report_hides_its_photos(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    send_photo(client, report)
    photo = report.photos.get()
    SpotterReport.objects.filter(pk=report.pk).update(rejected_at=timezone.now())
    client.force_login(person("viewer", "KD4VIE"))
    assert client.get(f"/photos/{photo.pk}/full/").status_code == 404


# --- editing ------------------------------------------------------------------------------------


def test_edit_adds_and_removes_photos(client, spotter, django_capture_on_commit_callbacks):  # noqa: F811
    from apps.reports import editing

    report = sent(client, spotter)
    send_photo(client, report, "first")
    first = report.photos.get()
    page = client.get(f"/reports/{report.public_id}/edit/").content.decode()
    assert f"/photos/{first.pk}/thumb/" in page
    item = editing.item_for(report)
    item["photos"] = {
        "status": "attached",
        "urls": ["https://example.org/c.jpg"],
        "files": 1,
        "remove": [first.pk],
    }
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"/reports/{report.public_id}/edit/save/",
            {"data": json.dumps(item), "photo": upload("new.jpg")},
        )
    assert response.status_code == 200 and response.json()["changed"]
    kinds = sorted(p.kind for p in report.photos.all())
    assert kinds == ["link", "upload"]
    assert not report.photos.filter(pk=first.pk).exists()
    with pytest.raises(FileNotFoundError):  # its files went with it
        photos.storage("local").open(first.file_name, "rb")
    change = ReportEdit.objects.get().changes
    photo_change = next(c for c in change if c["field"] == "Photos")
    assert photo_change["before"] == "1 photo"
    assert photo_change["after"] == "1 photo, 1 link: https://example.org/c.jpg"
    assert photo_change["public"]


def test_edit_to_no_photos_and_bad_upload(client, spotter):  # noqa: F811
    from apps.reports import editing

    report = sent(client, spotter)
    send_photo(client, report)
    item = editing.item_for(report)
    item["photos"] = {"status": "none"}
    bad = client.post(
        f"/reports/{report.public_id}/edit/save/",
        {"data": json.dumps(item), "photo": SimpleUploadedFile("x.jpg", b"nope")},
    )
    assert bad.status_code == 400 and "photos" in bad.json()["errors"]
    assert report.photos.count() == 1  # nothing changed
    client.post(
        f"/reports/{report.public_id}/edit/save/", json.dumps(item), content_type="application/json"
    )
    report.refresh_from_db()
    assert report.photos.count() == 0 and report.photo_status == "none"


# --- photo links copied (Config: fetch) -------------------------------------------------------


@pytest.fixture
def public_dns(monkeypatch):
    def fake(host, port, *args, **kwargs):
        if host.replace(".", "").isdigit():
            return [(2, 1, 6, "", (host, port))]
        ip = {"internal.example": "10.0.0.5", "metadata.example": "169.254.169.254"}.get(
            host, "93.184.215.14"
        )
        return [(2, 1, 6, "", (ip, port))]

    monkeypatch.setattr(photos.socket, "getaddrinfo", fake)


@respx.mock
def test_fetch_copies_linked_images(client, spotter, public_dns):  # noqa: F811
    photo_config.save(url_mode="fetch")
    respx.get("https://pics.example/hail.jpg").mock(
        return_value=httpx.Response(200, content=jpeg(), headers={"content-type": "image/jpeg"})
    )
    respx.get("https://pics.example/page").mock(
        return_value=httpx.Response(200, text="<html>", headers={"content-type": "text/html"})
    )
    client.force_login(spotter)
    from apps.reports import tasks

    queued = []
    import unittest.mock as m

    with m.patch.object(tasks.fetch_photo_link, "delay", lambda pk: queued.append(pk)):
        urls = ["https://pics.example/hail.jpg", "https://pics.example/page"]
        post(client, payload(photos={"urls": urls}))
    report = SpotterReport.objects.get()
    assert report.photos.filter(fetch_status="pending").count() == 2
    good, page = report.photos.order_by("sort")
    assert photos.fetch_link(good.pk) == "copied"
    assert photos.fetch_link(page.pk) == "failed"
    good.refresh_from_db()
    page.refresh_from_db()
    assert good.file_name and good.storage == "local"
    assert "isn't an image" in page.fetch_error


@respx.mock
def test_fetch_refuses_private_addresses_and_big_files(public_dns):
    with pytest.raises(photos.PhotoError, match="public internet"):
        photos.safe_get("http://internal.example/x.jpg", 1000)
    with pytest.raises(photos.PhotoError, match="public internet"):
        photos.safe_get("http://127.0.0.1/x.jpg", 1000)
    with pytest.raises(photos.PhotoError, match="standard web ports"):
        photos.safe_get("http://pics.example:8080/x.jpg", 1000)
    respx.get("https://pics.example/redirect").mock(
        return_value=httpx.Response(302, headers={"location": "http://metadata.example/latest"})
    )
    with pytest.raises(photos.PhotoError, match="public internet"):
        photos.safe_get("https://pics.example/redirect", 1000)
    respx.get("https://pics.example/big.jpg").mock(
        return_value=httpx.Response(
            200, content=b"x" * 5000, headers={"content-type": "image/jpeg"}
        )
    )
    with pytest.raises(photos.PhotoError, match="too large"):
        photos.safe_get("https://pics.example/big.jpg", 1000)


def test_link_mode_never_fetches(client, spotter):  # noqa: F811
    client.force_login(spotter)
    post(client, payload(photos={"urls": ["https://pics.example/a.jpg"]}))
    photo = ReportPhoto.objects.get()
    assert photo.fetch_status == "" and photos.fetch_link(photo.pk) == "off"


# --- share links (FR-117) ---------------------------------------------------------------------


def make_link(client, user, report):
    client.force_login(user)
    response = client.post(f"/reports/{report.public_id}/share/")
    assert response.status_code == 200
    return response.json()


def test_share_link_shows_one_report_to_anyone(client, spotter):  # noqa: F811
    report = sent(client, spotter, notes="Big hail on Main St")
    send_photo(client, report)
    photo = report.photos.get()
    viewer = person("viewer", "KD4VIE")
    made = make_link(client, viewer, report)
    assert made["expires"]  # 30 days by default
    again = make_link(client, viewer, report)
    assert again["url"] == made["url"]  # one live link per person
    path = made["url"].split("testserver", 1)[1]
    token = path.split("/")[2]
    client.logout()
    page = client.get(path)
    body = page.content.decode()
    assert page.status_code == 200 and "Big hail on Main St" in body
    assert page["X-Robots-Tag"] == "noindex, nofollow"
    assert f"/s/{token}/photos/{photo.pk}/thumb/" in body
    assert "+1205" not in body and "Phone" not in body  # no contacts
    assert client.get(f"/s/{token}/photos/{photo.pk}/full/").status_code == 200
    assert client.get(f"/s/{token}/photos/{photo.pk}/original/").status_code == 404
    assert client.get(f"/photos/{photo.pk}/full/").status_code == 403  # not other photos
    other = sent(client, spotter)
    send_photo(client, other, "other")
    client.logout()
    other_photo = other.photos.get()
    assert client.get(f"/s/{token}/photos/{other_photo.pk}/full/").status_code == 404
    assert ShareLink.objects.get().uses >= 2


def test_share_link_tampered_expired_revoked_or_removed(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    made = make_link(client, spotter, report)
    path = made["url"].split("testserver", 1)[1]
    client.logout()
    assert client.get(path[:-3] + "xx/").status_code == 404  # signature doesn't match
    link = ShareLink.objects.get()
    ShareLink.objects.filter(pk=link.pk).update(
        created_at=timezone.now() - timedelta(days=2), expires_at=timezone.now() - timedelta(days=1)
    )
    gone = client.get(path)
    assert gone.status_code == 404 and "isn't available" in gone.content.decode()
    ShareLink.objects.filter(pk=link.pk).update(expires_at=None)
    assert client.get(path).status_code == 200
    SpotterReport.objects.filter(pk=report.pk).update(rejected_at=timezone.now())
    assert client.get(path).status_code == 404
    SpotterReport.objects.filter(pk=report.pk).update(rejected_at=None)
    # Someone else can't revoke; the sender can.
    client.force_login(person("viewer", "KD4VIE"))
    client.post(f"/reports/{report.public_id}/share/revoke/")
    assert ShareLink.objects.get().revoked_at is None
    client.force_login(spotter)
    client.post(f"/reports/{report.public_id}/share/revoke/")
    assert ShareLink.objects.get().revoked_at is not None
    client.logout()
    assert client.get(path).status_code == 404


def test_share_link_lifetime_setting(client, spotter):  # noqa: F811
    photo_config.save(share_days=0)
    report = sent(client, spotter)
    assert make_link(client, spotter, report)["expires"] == ""
    assert ShareLink.objects.get().expires_at is None
    client.logout()
    assert client.post(f"/reports/{report.public_id}/share/").status_code == 403


# --- elsewhere ---------------------------------------------------------------------------------


def test_slack_line(client, spotter):  # noqa: F811
    from apps.slack.blocks import spotter_report_message

    client.force_login(spotter)
    post(client, payload(photos={"urls": ["https://pics.example/a.jpg"], "files": 1}))
    report = SpotterReport.objects.get()
    send_photo(client, report)
    _text, blocks = spotter_report_message(report)
    text = json.dumps(blocks)
    assert "1 photo*" in text and "<https://pics.example/a.jpg|link 1>" in text
    report.photos.all().delete()
    report.photo_status = "on_request"
    report.save()
    assert "Available on request" in json.dumps(spotter_report_message(report)[1])


def test_report_log_and_net_queue_show_photos(client, spotter):  # noqa: F811
    from apps.reports import log

    report = sent(client, spotter)
    send_photo(client, report)
    rows = [log.row(r, "UTC") for r in log.reports(log.LogFilter.from_query({}, "UTC"))]
    assert rows[0]["photos"] == "1 photo"
    assert "Photos" in log.to_csv(rows).splitlines()[0]


def test_report_form_has_photo_section(client, spotter):  # noqa: F811
    client.force_login(spotter)
    body = client.get("/report/").content.decode()
    assert "Add photos or links" in body and "Available on request" in body
    assert '"maxPhotos": 5' in body
    photo_config.save(enabled=False)
    assert "Add photos or links" not in client.get("/report/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_config_photos_page(admin_client, monkeypatch):
    page = admin_client.get("/config/photos/").content.decode()
    assert "Store uploaded photos on" in page and "Share links work for" in page
    base = {
        "enabled": "on",
        "storage": "s3",
        "s3_addressing": "path",
        "serve": "proxy",
        "max_px": "2048",
        "max_mb": "10",
        "max_photos": "3",
        "url_mode": "link",
        "share_days": "7",
        "slack_photos": "post",
    }
    missing = admin_client.post("/config/photos/", base)
    assert missing.status_code == 200 and "Needed for S3 storage" in missing.content.decode()
    monkeypatch.setattr(photos, "check_storage", lambda name: None)
    response = admin_client.post(
        "/config/photos/",
        {
            **base,
            "s3_bucket": "storm-photos",
            "s3_endpoint": "http://minio:9000",
            "s3_access_key": "AKIDEXAMPLE",
            "s3_secret": "not-a-real-secret",
        },
    )
    assert response.status_code == 302, response.context["form"].errors
    cfg = photo_config.get()
    assert (cfg["storage"], cfg["max_px"], cfg["max_photos"], cfg["share_days"]) == (
        "s3",
        2048,
        3,
        7,
    )
    assert cfg["s3_secret_encrypted"] and "not-a-real-secret" not in str(cfg)
    store = photos.storage("s3")
    assert store.bucket_name == "storm-photos" and store.endpoint_url == "http://minio:9000"
    assert store.addressing_style == "path" and store.secret_key == "not-a-real-secret"
    # Leaving the secret blank keeps it.
    admin_client.post(
        "/config/photos/", {**base, "s3_bucket": "storm-photos", "s3_access_key": "AKIDEXAMPLE"}
    )
    assert photo_config.get()["s3_secret_encrypted"] == cfg["s3_secret_encrypted"]
    photos.forget_storages()


def test_device_read_metadata_kept_for_net_control(client, spotter):  # noqa: F811
    """Shrinking on the phone drops the file's metadata; the device sends what it read."""
    report = sent(client, spotter)
    meta = {"at": "2026:12:04 19:31:05", "offset": "-06:00", "lat": 33.3, "lon": -86.81}
    client.post(
        f"/reports/{report.public_id}/photos/",
        {"photo": upload(), "key": "m", "meta": json.dumps(meta)},
    )
    photo = report.photos.get()
    assert photo.taken_at.isoformat() == "2026-12-05T01:31:05+00:00"
    assert (round(photo.taken_location.y, 2), round(photo.taken_location.x, 2)) == (33.3, -86.81)
    assert not Image.open(io.BytesIO(stored(photo))).getexif()
    assert photos.client_meta({"lat": 95, "lon": 0}, "UTC") == (None, None)
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    client.force_login(mod)
    assert "33.3000, -86.8100" in client.get(f"/reports/{report.public_id}/").content.decode()


def test_swapping_a_photo_is_recorded_and_sender_sees_hidden_own(client, spotter):  # noqa: F811
    from apps.reports import editing

    report = sent(client, spotter)
    send_photo(client, report, "one")
    first = report.photos.get()
    first.hidden_at = timezone.now()
    first.save()
    assert client.get(f"/photos/{first.pk}/thumb/").status_code == 200  # the sender's own
    item = editing.item_for(report)
    item["photos"] = {"status": "attached", "files": 1, "remove": [first.pk]}
    response = client.post(
        f"/reports/{report.public_id}/edit/save/",
        {"data": json.dumps(item), "photo": upload("other.jpg"), "photo_meta": "[null]"},
    )
    assert response.json()["changed"]
    change = next(c for c in ReportEdit.objects.get().changes if c["field"] == "Photos")
    assert change["after"] == "1 photo (1 added, 1 removed)"


# --- photos in Slack ----------------------------------------------------------------------------


def _images(blocks):
    return [b for b in blocks if b.get("type") == "image" and "map" not in b["alt_text"].lower()]


@pytest.fixture
def slack_bot(monkeypatch):
    from apps.core.crypto import encrypt
    from apps.slack import maps, relay
    from apps.slack.models import RelayStream, SlackConfig

    from .test_ingest_relay import FakeBot
    from .test_reports import bot as make  # noqa: F401

    class Bot(FakeBot):
        def __init__(self):
            super().__init__()
            self.blocks = []

        def post(self, channel, text, blocks, thread_ts=None, reply_broadcast=False):
            self.blocks.append(blocks)
            return super().post(channel, text, blocks, thread_ts, reply_broadcast)

        def update(self, channel, ts, text, blocks):
            self.blocks.append(blocks)
            return super().update(channel, ts, text, blocks)

    fake = Bot()
    monkeypatch.setattr(relay, "make_bot", lambda token: fake)
    monkeypatch.setattr(maps, "render_point_png", lambda point, color="#FF00FF", icon=None: b"png")
    config = SlackConfig.objects.get(id=1)
    config.delivery_method = "bot"
    config.bot_token_encrypted = encrypt("xoxb-test")
    config.save()
    RelayStream.objects.filter(code="spotter").update(is_enabled=True, channel_id="C0SPOT")
    return fake


def test_bot_posts_photos_uploads_once_and_removes_hidden(client, spotter, slack_bot, monkeypatch):  # noqa: F811
    from apps.slack import relay
    from apps.slack import tasks as slack_tasks

    deleted = []
    monkeypatch.setattr(slack_tasks.delete_slack_files, "delay", lambda ids: deleted.extend(ids))
    report = sent(client, spotter)
    send_photo(client, report, "a")
    send_photo(client, report, "b")
    assert relay.relay_spotter_report(report.pk) == "new"
    images = _images(slack_bot.blocks[-1])
    assert len(images) == 2 and all("slack_file" in i for i in images)
    assert "2 photos* below" in json.dumps(slack_bot.blocks[-1])
    uploads = [c for c in slack_bot.calls if c[0] == "upload_file"]
    assert len(uploads) == 2
    relay.refresh_spotter_post(report.pk)  # redraw: the same Slack files
    assert len([c for c in slack_bot.calls if c[0] == "upload_file"]) == 2
    first = report.photos.order_by("pk").first()
    file_id = first.slack_file_id
    assert file_id
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    from django.test import TestCase  # noqa: F401  (on_commit below)

    with TestCase.captureOnCommitCallbacks(execute=True):
        photos.hide(first, mod)
    assert deleted == [file_id]
    relay.refresh_spotter_post(report.pk)
    assert len(_images(slack_bot.blocks[-1])) == 1


def test_bot_count_only_setting(client, spotter, slack_bot):  # noqa: F811
    from apps.slack import relay

    photo_config.save(slack_photos="count")
    report = sent(client, spotter)
    send_photo(client, report)
    relay.relay_spotter_report(report.pk)
    assert not _images(slack_bot.blocks[-1])
    assert "sign in to see them" in json.dumps(slack_bot.blocks[-1])


def test_bot_late_photos_redraw_the_post(client, spotter, slack_bot):  # noqa: F811
    from apps.slack import relay

    report = sent(client, spotter)
    relay.relay_spotter_report(report.pk)
    assert not _images(slack_bot.blocks[-1])
    send_photo(client, report)
    assert relay.relay_spotter_photos(report.pk) == "updated"
    assert len(_images(slack_bot.blocks[-1])) == 1


def test_webhook_posts_photos_from_signed_links(client, spotter, monkeypatch):  # noqa: F811
    from apps.core.crypto import encrypt
    from apps.slack import maps, relay
    from apps.slack.models import RelayStream, SlackConfig

    from .test_ingest_relay import FakeWebhook

    hook = FakeWebhook()
    monkeypatch.setattr(relay, "make_webhook", lambda url: hook)
    monkeypatch.setattr(maps, "render_point_png", lambda point, color="#FF00FF", icon=None: b"png")
    monkeypatch.setattr(maps, "publish_png", lambda png: "https://example.org/relay-maps/x.png")
    SlackConfig.objects.filter(id=1).update(delivery_method="webhook")
    RelayStream.objects.filter(code="spotter").update(
        is_enabled=True, webhook_url_encrypted=encrypt("https://hooks.slack.com/services/T/B/x")
    )
    report = sent(client, spotter)
    send_photo(client, report, "early")
    relay.relay_spotter_report(report.pk)
    (image,) = _images(hook.blocks[-1])
    url = image["image_url"]
    assert "/slack-photos/" in url
    send_photo(client, report, "late")
    assert relay.relay_spotter_photos(report.pk) == "updated"
    assert hook.posts[-1].startswith("Photos for spotter report")
    assert len(_images(hook.blocks[-1])) == 1  # only the one not posted yet
    assert relay.relay_spotter_photos(report.pk) == "skip"
    client.logout()
    path = (
        url.split("localhost:8000", 1)[-1]
        if "localhost:8000" in url
        else "/" + url.split("/", 3)[3]
    )
    assert client.get(path).status_code == 200  # Slack fetches it without signing in
    assert client.get(path[:-3] + "xx/").status_code == 404
    photo = report.photos.order_by("pk").first()
    photo.hidden_at = timezone.now()
    photo.save()
    assert client.get(path).status_code == 404
