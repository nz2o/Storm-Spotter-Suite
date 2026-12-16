"""Profile photos: uploads, sign-in photos, which one shows, who sees it (FR-94, FR-95, FR-180)."""

import io

import pytest
from allauth.socialaccount.models import SocialAccount
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import reverse
from PIL import Image

from apps.accounts import avatars, removal
from apps.accounts.models import Avatar, User

from .test_nets import office, person  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def image(w=400, h=200, fmt="PNG", color=(200, 30, 30, 255)):
    img = Image.new("RGBA" if fmt == "PNG" else "RGB", (w, h), color if fmt == "PNG" else color[:3])
    out = io.BytesIO()
    img.save(out, fmt)
    return out.getvalue()


def upload_file(data=None, name="me.png"):
    return SimpleUploadedFile(name, data or image(), content_type="image/png")


@pytest.fixture
def fetched(monkeypatch):
    """safe_get stand-in: records the links asked for and returns an image."""
    calls = []

    def fake(url, max_bytes, hops=3):
        calls.append(url)
        return image(600, 600, "JPEG")

    monkeypatch.setattr("apps.reports.photos.safe_get", fake)
    return calls


# --- processing ----------------------------------------------------------------------------


def test_photo_is_cropped_to_a_square_not_stretched():
    out = Image.open(io.BytesIO(avatars.square_jpeg(image(800, 300))))
    assert out.format == "JPEG" and out.size == (256, 256)
    small = Image.open(io.BytesIO(avatars.square_jpeg(image(120, 90))))
    assert small.size == (90, 90)  # never enlarged


def test_metadata_is_dropped():
    img = Image.new("RGB", (300, 300), (10, 10, 10))
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"  # Make
    raw = io.BytesIO()
    img.save(raw, "JPEG", exif=exif)
    out = Image.open(io.BytesIO(avatars.square_jpeg(raw.getvalue())))
    assert not out.getexif()


def test_non_images_are_refused():
    with pytest.raises(avatars.AvatarError):
        avatars.square_jpeg(b"<html>not a photo</html>")
    with pytest.raises(avatars.AvatarError):
        avatars.square_jpeg(b"")


# --- uploads -------------------------------------------------------------------------------


def test_upload_replaces_the_old_file():
    sam = person("sam", "KD4SAM")
    first = avatars.upload(sam, upload_file())
    second = avatars.upload(sam, upload_file(image(100, 100)))
    assert Avatar.objects.filter(user=sam).count() == 1
    assert first.file_name != second.file_name
    assert avatars.read_bytes(second)[:2] == b"\xff\xd8"


def test_upload_limits_and_switch():
    sam = person("sam", "KD4SAM")
    avatars.save_config({"max_mb": 1})
    with pytest.raises(avatars.AvatarError, match="over 1 MB"):
        avatars.upload(sam, upload_file(b"x" * (1024 * 1024 + 1)))
    avatars.save_config({"uploads": False})
    with pytest.raises(avatars.AvatarError, match="turned off"):
        avatars.upload(sam, upload_file())


def test_profile_upload_choose_and_remove(client):
    sam = person("sam", "KD4SAM")
    client.force_login(sam)
    url = reverse("account_photo")
    resp = client.post(url, {"action": "upload", "photo": upload_file()})
    assert resp.status_code == 302 and resp["Location"].endswith("#photo")
    assert avatars.pick(sam).source == "upload"
    client.post(url, {"choice": "none"})
    sam.refresh_from_db()
    assert sam.avatar_choice == "none" and avatars.pick(sam) is None
    client.post(url, {"choice": "bogus"})
    sam.refresh_from_db()
    assert sam.avatar_choice == "none"
    client.post(url, {"choice": "auto"})
    client.post(url, {"action": "remove"})
    assert not Avatar.objects.filter(user=sam).exists()
    page = client.get(reverse("account_profile"))
    assert b'id="photo"' in page.content and b"Upload" in page.content


# --- sign-in photos ------------------------------------------------------------------------


def test_signin_photo_links():
    slack = {
        "https://slack.com/user_image_512": "https://avatars.slack-edge.com/2026/abc_512.jpg",
        "picture": "https://avatars.slack-edge.com/2026/abc_192.jpg",
    }
    assert avatars.signin_photo_url("slack", slack).endswith("abc_512.jpg")
    default = {"picture": "https://a.slack-edge.com/df10d/img/avatars/ava_0001-512.png"}
    assert avatars.signin_photo_url("slack", default) == ""
    google = {"picture": "https://lh3.googleusercontent.com/a/xyz=s96-c"}
    assert avatars.signin_photo_url("google", google).endswith("=s512-c")
    assert avatars.signin_photo_url("google", {"picture": "http://insecure/x.jpg"}) == ""
    assert avatars.signin_photo_url("microsoft", {"picture": "https://x/y.jpg"}) == ""


def test_signin_photo_is_copied_once_and_refreshed_when_it_changes(fetched):
    sam = person("sam", "KD4SAM")
    acct = SocialAccount.objects.create(
        user=sam, provider="slack", uid="T1_U1",
        extra_data={"https://slack.com/user_image_512": "https://avatars.slack-edge.com/a.jpg"},
    )  # fmt: skip
    assert avatars.refresh_signin(sam.pk, "slack") == "copied"
    assert avatars.refresh_signin(sam.pk, "slack") == "same"
    assert len(fetched) == 1
    acct.extra_data = {"https://slack.com/user_image_512": "https://avatars.slack-edge.com/b.jpg"}
    acct.save()
    assert avatars.refresh_signin(sam.pk, "slack") == "copied"
    assert Avatar.objects.get(user=sam, source="slack").source_url.endswith("b.jpg")
    acct.extra_data = {}
    acct.save()
    assert avatars.refresh_signin(sam.pk, "slack") == "none"
    assert not Avatar.objects.filter(user=sam).exists()


def test_signin_photo_off_by_config(fetched):
    sam = person("sam", "KD4SAM")
    SocialAccount.objects.create(
        user=sam, provider="google", uid="g1",
        extra_data={"picture": "https://lh3.googleusercontent.com/a/x=s96-c"},
    )  # fmt: skip
    avatars.save_config({"order": "slack"})
    assert avatars.refresh_signin(sam.pk, "google") == "off"
    assert fetched == []


def test_signing_in_with_slack_queues_the_photo(fetched, django_capture_on_commit_callbacks):
    from allauth.socialaccount.models import SocialLogin
    from allauth.socialaccount.signals import social_account_updated

    sam = person("sam", "KD4SAM")
    acct = SocialAccount.objects.create(
        user=sam, provider="slack", uid="T1_U1",
        extra_data={"https://slack.com/user_image_512": "https://avatars.slack-edge.com/a.jpg"},
    )  # fmt: skip
    login = SocialLogin(user=sam, account=acct)
    with django_capture_on_commit_callbacks(execute=True):
        social_account_updated.send(sender=SocialLogin, request=None, sociallogin=login)
    assert Avatar.objects.filter(user=sam, source="slack").exists()


def test_refresh_everyone_counts_linked_accounts(fetched):
    for name in ("amy", "bob"):
        u = person(name, "KD4" + name.upper())
        SocialAccount.objects.create(
            user=u, provider="slack", uid=f"T1_{name}",
            extra_data={"picture": f"https://avatars.slack-edge.com/{name}.jpg"},
        )  # fmt: skip
    assert avatars.refresh_everyone() == 2
    assert Avatar.objects.filter(source="slack").count() == 2


# --- which photo shows ---------------------------------------------------------------------


def _have(user, *sources):
    for source in sources:
        avatars._put(user, source, image(), f"https://example.org/{source}.jpg")


def test_pick_order_choice_and_admin_settings():
    sam = person("sam", "KD4SAM")
    _have(sam, "upload", "slack", "google")
    assert avatars.pick(sam).source == "upload"
    sam.avatar_choice = "google"
    assert avatars.pick(sam).source == "google"
    avatars.save_config({"order": "slack"})
    assert avatars.pick(sam).source == "upload"  # Google turned off: automatic order
    avatars.save_config({"uploads": False, "order": "google,slack"})
    sam.avatar_choice = "auto"
    assert avatars.pick(sam).source == "google"
    avatars.save_config({"order": ""})
    assert avatars.pick(sam) is None


# --- who sees it ---------------------------------------------------------------------------


def test_photo_file_follows_sharing(client):
    sam, vic = person("sam", "KD4SAM"), person("vic", "KD4VIC")
    _have(sam, "upload")
    url = reverse("person-photo", args=[sam.pk])
    assert client.get(url).status_code == 404  # signed out
    client.force_login(vic)
    resp = client.get(url)
    assert resp.status_code == 200 and resp["Content-Type"] == "image/jpeg"
    assert "private" in resp["Cache-Control"]
    sam.profile_sharing = {"photo": "officials"}
    sam.save()
    assert client.get(url).status_code == 404
    client.force_login(sam)
    assert client.get(url).status_code == 200  # always yourself


def test_suspended_persons_photo_is_hidden_from_others(client):
    sam, vic = person("sam", "KD4SAM"), person("vic", "KD4VIC")
    _have(sam, "upload")
    User.objects.filter(pk=sam.pk).update(is_active=False)
    client.force_login(vic)
    assert client.get(reverse("person-photo", args=[sam.pk])).status_code == 404


def test_tag_shows_initials_without_a_photo_and_image_with_one():
    sam, vic = person("sam", "KD4SAM"), person("vic", "KD4VIC")
    request = RequestFactory().get("/")
    request.user = vic
    tpl = Template("{% load accounts_tags %}{% avatar who 40 %}")
    html = tpl.render(Context({"request": request, "who": sam}))
    assert "initials" in html and ">SO<" in html and "--avatar-size:40px" in html
    _have(sam, "upload")
    sam = User.objects.get(pk=sam.pk)
    html = tpl.render(Context({"request": request, "who": sam}))
    assert "<img" in html and reverse("person-photo", args=[sam.pk]) in html
    sam.profile_sharing = {"photo": "officials"}
    sam.save()
    html = tpl.render(Context({"request": request, "who": sam}))
    assert "<img" not in html and "initials" in html


def test_directory_and_person_page_show_photos(client):
    sam, vic = person("sam", "KD4SAM"), person("vic", "KD4VIC")
    _have(sam, "upload")
    client.force_login(vic)
    photo = reverse("person-photo", args=[sam.pk]).encode()
    assert photo in client.get(reverse("people")).content
    assert photo in client.get(reverse("person", args=[sam.pk])).content


def test_removed_accounts_lose_their_photos(django_capture_on_commit_callbacks):
    sam, admin = person("sam", "KD4SAM"), person("ada", "KD4ADA")
    admin.is_staff = admin.is_superuser = True
    admin.save()
    _have(sam, "upload", "slack")
    names = list(Avatar.objects.filter(user=sam).values_list("file_name", flat=True))
    with django_capture_on_commit_callbacks(execute=True):
        removal.remove_user(sam, admin, "other", "anonymize")
    assert not Avatar.objects.filter(user_id=sam.pk).exists()
    assert not any(avatars.storage().exists(n) for n in names)


# --- Config → Accounts ---------------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_console_saves_photo_settings(admin_client):
    page = admin_client.get(reverse("console:accounts"))
    assert b'id="photos"' in page.content
    admin_client.post(reverse("console:account-photos"), {"order": "google", "max_mb": "99"})
    cfg = avatars.get_config()
    assert cfg == {"uploads": False, "order": "google", "max_mb": 20}


# --- photos as location icons --------------------------------------------------------------


def test_map_photos_follow_sharing():
    sam, vic, ann = person("sam", "KD4SAM"), person("vic", "KD4VIC"), person("ann", "KD4ANN")
    _have(sam, "upload")
    _have(ann, "upload")
    ann.profile_sharing = {"photo": "officials"}
    ann.save()
    photos = avatars.map_photos(vic, [sam, ann, vic])
    assert set(photos) == {sam.pk} and photos[sam.pk].startswith(f"/people/{sam.pk}/photo/?v=")
    assert avatars.map_photos(ann, [ann]) == {ann.pk: avatars.url_for(ann, avatars.pick(ann))}


def test_own_marker_gets_my_photo():
    from apps.accounts import presence

    sam = person("sam", "KD4SAM")
    assert presence.map_config(sam)["photo"] == ""
    _have(sam, "upload")
    sam = User.objects.get(pk=sam.pk)  # a new request loads the person afresh
    assert presence.map_config(sam)["photo"].startswith(f"/people/{sam.pk}/photo/")


def test_net_station_icon_is_the_photo(client, office):  # noqa: F811
    from django.contrib.gis.geos import Point

    from apps.nets import service

    ncs, sam = person("ncs", "K4NCS", role=True), person("sam", "KD4SAM")
    _have(sam, "upload")
    net = service.activate(ncs, "Tuesday net", [office])
    service.check_in(net, sam, "KD4SAM", "mobile")
    net.stations.update(location=Point(-86.7, 33.4, srid=4326))
    client.force_login(ncs)
    (station,) = client.get(f"/net/{net.pk}/map/").json()["stations"]["features"]
    assert station["properties"]["photo"].startswith(f"/people/{sam.pk}/photo/")


def test_aprs_station_of_a_registered_person_gets_their_photo():
    from apps.aprs.views import add_photos

    sam, vic = person("sam", "KD4SAM"), person("vic", "KD4VIC")
    _have(sam, "upload")
    stations = [
        {"call": "KD4SAM-9", "kind": "moving"},
        {"call": "KD4SAM-13", "kind": "weather"},
        {"call": "N0BODY", "kind": "moving"},
    ]
    add_photos(vic, stations)
    assert stations[0]["photo"].startswith(f"/people/{sam.pk}/photo/")
    assert "photo" not in stations[1] and "photo" not in stations[2]
    from django.contrib.auth.models import AnonymousUser

    anon = [{"call": "KD4SAM-9", "kind": "moving"}]
    add_photos(AnonymousUser(), anon)
    assert "photo" not in anon[0]
