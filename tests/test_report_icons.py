"""Report-type map icons (Config → Report icons) and the Fire / Structural damage / Downed
power lines kinds."""

import io

import pytest
from PIL import Image

from apps.placefiles import feeds
from apps.reports import icons
from apps.reports.models import ReportIcon, SpotterReport
from apps.reports.validation import Invalid, clean_report

from .test_reports import no_celery, payload, post, spotter  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fresh():
    icons.clear()
    yield
    icons.clear()


def png(w=200, h=200, fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (200, 30, 30)).save(out, fmt)
    return out.getvalue()


def test_the_most_significant_kind_wins_unless_the_combination_has_an_icon():
    assert icons.choose(["hail"])["emoji"] == "🧊"
    both = icons.choose(["hail", "tornado"])
    assert both["key"] == "tornado" and both["emoji"] == "🌪️"
    ReportIcon.objects.create(kinds=["hail", "tornado"], emoji="😱")
    icons.clear()
    combo = icons.choose(["tornado", "hail"])
    assert combo["key"] == "hail+tornado" and combo["emoji"] == "😱"
    assert combo["label"] == "Hail + Tornado"
    assert icons.choose(["tornado", "hail", "wind"])["key"] == "tornado"  # exact matches only
    assert icons.choose([], hazard="flooding")["key"] == "flooding"  # an old hazard-only report
    assert icons.choose([], hazard="misc")["key"] == "other"


@pytest.mark.parametrize("text", ["🌪️", "⚡", "👨‍👩‍👧", "🇺🇸", "1️⃣", "👍🏽"])
def test_any_emoji_is_accepted(text):
    assert icons.clean_emoji(f" {text} ") == text


@pytest.mark.parametrize("text", ["", "A", "ab", "🌪 🌪", "1", "→x", "<b>"])
def test_text_that_isnt_an_emoji_is_refused(text):
    with pytest.raises(icons.IconError):
        icons.clean_emoji(text)


def test_pictures_must_be_small_pngs():
    data, digest = icons.clean_png(png(200, 100))
    image = Image.open(io.BytesIO(data))
    assert image.format == "PNG" and image.size == (48, 24) and len(digest) == 16
    for bad in (png(300, 40), png(20, 20, "JPEG"), b"not a picture", b"x" * 300_000):
        with pytest.raises(icons.IconError):
            icons.clean_png(bad)


def test_new_kinds_can_be_reported(client, spotter):  # noqa: F811
    client.force_login(spotter)
    misc = [{"kind": "fire", "description": "Barn on fire"}, {"kind": "downed_lines"}]
    assert post(client, payload(category="misc", observations=misc)).status_code == 201
    report = SpotterReport.objects.get()
    assert {o.kind for o in report.observations.all()} == {"fire", "downed_lines"}
    assert icons.for_report(report)["emoji"] == "🔌"  # downed lines rank before fire
    with pytest.raises(Invalid):
        clean_report(payload(observations=[{"kind": "structural_damage"}]))  # describe it
    severe = [{"kind": "structural_damage", "description": "Roof off a house"}]
    assert post(client, payload(observations=severe)).status_code == 201
    assert SpotterReport.objects.latest("created_at").hazard_id == "wind_damage"


def test_map_features_carry_the_icon(client, spotter):  # noqa: F811
    from apps.core import mapdata

    client.force_login(spotter)
    assert post(client, payload()).status_code == 201
    ReportIcon.objects.create(kinds=["hail"], emoji="🥎")
    icons.clear()
    feature = mapdata.map_payload()["reports"]["features"][0]
    assert feature["properties"]["icon"] == {
        "key": "hail",
        "label": "Hail",
        "emoji": "🥎",
        "img": "",
    }


@pytest.mark.urls("spotter.urls_admin")
def test_config_page_sets_emoji_pictures_and_combinations(client, admin_user, settings):
    from django.core.files.uploadedfile import SimpleUploadedFile

    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    page = client.get("/config/report-icons/").content.decode()
    assert 'name="emoji_tornado"' in page and 'name="png_fire"' in page
    assert 'href="/config/report-icons/"' in page and "Structural damage" in page
    client.post(
        "/config/report-icons/",
        {
            "emoji_hail": "🥎",
            "emoji_wind": "nope",
            "png_tornado": SimpleUploadedFile("t.png", png(64, 64), "image/png"),
            "new_kinds": ["tornado", "hail"],
            "new_emoji": "😱",
        },
    )
    saved = {tuple(r.kinds): r for r in ReportIcon.objects.all()}
    assert saved[("hail",)].emoji == "🥎"
    assert ("wind",) not in saved  # refused, not saved
    assert saved[("tornado",)].image_hash and saved[("tornado",)].emoji == "🌪️"
    combo = saved[("hail", "tornado")]
    assert combo.emoji == "😱"
    page = client.get("/config/report-icons/").content.decode()
    assert "data:image/png;base64," in page and 'name="delete_c' in page
    client.post("/config/report-icons/", {"reset_hail": "on", f"delete_c{combo.pk}": "on"})
    assert [r.kinds for r in ReportIcon.objects.all()] == [["tornado"]]


def test_uploaded_pictures_are_served_publicly(client):
    data, digest = icons.clean_png(png(30, 30))
    row = ReportIcon.objects.create(kinds=["fire"], image=data, image_hash=digest)
    entry = icons.choose(["fire"])
    assert entry["img"] == f"/report-icons/{row.pk}.png?v={digest}"
    response = client.get(entry["img"])
    assert response.status_code == 200 and response.content == data
    assert "immutable" in response["Cache-Control"]
    assert client.get("/report-icons/999.png").status_code == 404


def test_gr_sheet_has_a_cell_per_icon_and_changes_with_them(client):
    before = feeds.icon_sheet("reports")
    cells = feeds.icon_count("reports")
    assert cells == len(feeds.icon_colors("reports")) + len(icons.every_entry())
    assert Image.open(io.BytesIO(before)).size == (22 * cells, 22)
    ReportIcon.objects.create(kinds=["hail", "tornado"], emoji="😱")
    icons.clear()
    after = feeds.icon_sheet("reports")
    assert after != before and Image.open(io.BytesIO(after)).width == 22 * (cells + 1)


def test_badge_draws_without_the_emoji_font(monkeypatch):
    monkeypatch.setattr(icons, "EMOJI_FONT", "/nonexistent.ttf")
    icons._emoji_image.cache_clear()
    badge = icons.badge(icons.choose(["hail"]), 30, ring="#00C000")
    assert badge.size == (30, 30) and badge.getpixel((15, 15))[3] == 255
    icons._emoji_image.cache_clear()
