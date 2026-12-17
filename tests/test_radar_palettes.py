"""Radar colour tables (FR-89): built-ins, GR2Analyst palettes, site default, per person."""

import io

import numpy as np
import pytest
from PIL import Image

from apps.alerts import level3, palettes, radar
from tests.test_map_radar import NOW, l2_sweep, sites  # noqa: F401 - fixture

pytestmark = pytest.mark.django_db
ADMIN_URLS = pytest.mark.urls("spotter.urls_admin")

BR = """; a GR2Analyst reflectivity palette
Product: BR
Units: DBZ
Step: 5
Color: 10 0 0 255
Color: 20 0 255 0 0 128 0
SolidColor: 40 255 0 0
Color: 60 255 255 255
"""
BV_KTS = """Product: BV
Units: KTS
Color: -50 0 255 0
Color: 0 128 128 128
Color: 50 255 0 0
RF: 119 0 125
"""


def test_parse_reads_product_entries_and_comments():
    parsed = palettes.parse(BR)
    assert parsed["moment"] == "REF" and parsed["scale"] == 1.0
    assert [e[0] for e in parsed["entries"]] == [10, 20, 40, 60]
    assert parsed["entries"][1][2] == (0, 128, 0, 255)  # second colour of a band
    assert parsed["entries"][2][3] is True  # SolidColor


def test_colormap_blends_solid_and_clear_below():
    colormap = palettes.gr_colormap(palettes.parse(BR))
    out = colormap(np.array([5.0, 10.0, 15.0, 20.0, 30.0, 45.0, 70.0]))
    assert out[0][3] == 0  # under the first entry: clear
    assert tuple(out[1][:3]) == (0, 0, 255)
    assert tuple(out[2][:3]) == (0, 128, 128)  # halfway from blue to green
    assert tuple(out[3][:3]) == (0, 255, 0)
    assert tuple(out[4][:3]) == (0, 192, 0)  # halfway along its own two colours
    assert tuple(out[5][:3]) == (255, 0, 0)  # solid band
    assert tuple(out[6][:4]) == (255, 255, 255, 255)  # over the last: the last colour


def test_velocity_palette_in_knots_converts_from_ms():
    parsed = palettes.parse(BV_KTS)
    assert parsed["moment"] == "VEL" and parsed["scale"] == pytest.approx(1.943844)
    colormap = palettes.gr_colormap(parsed)
    toward = colormap(np.array([-25.72]))  # m/s, = -50 kt
    assert tuple(toward[0][:3]) == (0, 255, 0)
    scale = palettes.gr_scale(parsed)
    assert scale[0][0] == -50 and scale[-1][2].endswith("kt")


@pytest.mark.parametrize(
    ("text", "moment", "message"),
    [
        ("", None, "empty"),
        ("Color: 10 0 0 255\nColor: 20 0 255 0", None, "no Product line"),
        ("Product: ET\nColor: 1 0 0 0\nColor: 2 0 0 0", None, "isn't one the map draws"),
        ("Product: BR\nColor: 10 0 0 255", None, "at least two"),
        ("Product: BR\nColor: 10 0 0 300\nColor: 20 0 0 0", None, "0 to 255"),
        ("Product: BR\nColor: 10 0 0\nColor: 20 0 0 0", None, "needs 3"),
        ("Product: BR\nColor: x 0 0 0\nColor: 20 0 0 0", None, "starts with a value"),
    ],
)
def test_parse_errors(text, moment, message):
    with pytest.raises(palettes.PaletteError, match=message):
        palettes.parse(text, moment)


def test_product_from_form_when_file_has_none():
    text = "Color: 0.2 0 0 0\nColor: 1.05 255 255 255"
    assert palettes.parse(text, "RHO")["moment"] == "RHO"


def test_add_default_and_remove(admin_user):
    assert palettes.get("REF").id == "nws"
    added = palettes.add("Bright", BR, by=admin_user)
    assert added.moment == "REF" and not added.builtin
    with pytest.raises(palettes.PaletteError, match="already"):
        palettes.add("bright", BR)
    assert [p.id for p in palettes.palettes("REF")] == ["nws", added.id]
    assert palettes.get("REF", added.id).id == added.id
    assert palettes.get("REF", "nope").id == "nws"  # unknown: the site default
    palettes.set_defaults({"REF": added.id, "VEL": "nope"})
    assert palettes.get("REF").id == added.id and palettes.get("VEL").id == "classic"
    config = palettes.map_config()
    assert config["defaults"]["REF"] == added.id and config["moments"]["N0C"] == "RHO"
    assert config["choices"]["REF"][1][:2] == [added.id, "Bright"]
    palettes.remove(added.id)
    assert palettes.get("REF").id == "nws"  # its default went with it


def test_map_radar_uses_the_chosen_palette(sites, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        radar,
        "l2_latest",
        lambda site, moment, now=None, max_age=None: ("20261201-013805", l2_sweep(), "real-time"),
    )
    plain = radar.map_radar("N0B", "BMX", now=NOW)
    assert plain["url"].endswith("/REF/{z}/{x}/{y}.png") and plain["palette"] == "nws"
    added = palettes.add("Bright", BR)
    info = radar.map_radar("N0B", "BMX", now=NOW, palette=added.id)
    assert info["url"].endswith(f"/REF/{{z}}/{{x}}/{{y}}.png?p={added.id}&v={added.version}")
    assert info["scale"][0][0] == 10 and info["palette"] == added.id
    # A source that sends its own colours says so.
    iem = radar.map_radar("N0B", "BMX", now=NOW, source="iem", palette=added.id)
    assert iem["source"] == "iem" and iem["sourceLabel"].endswith("its own colours")


def test_tile_endpoint_draws_with_the_palette(client, sites, monkeypatch):  # noqa: F811
    monkeypatch.setattr(radar, "l2_cached_sweep", lambda site, stamp, moment: l2_sweep(level=150))
    added = palettes.add(
        "Solid red", "Product: BR\nSolidColor: -40 255 0 0\nSolidColor: 90 255 0 0"
    )
    url = "/map/radar/l2/BMX/20261201-013805/REF/8/66/102.png"
    tile = Image.open(io.BytesIO(client.get(f"{url}?p={added.id}").content)).convert("RGBA")
    colours = {c for _n, c in tile.getcolors(65536) if c[3]}
    assert colours == {(255, 0, 0, 255)}
    default = Image.open(io.BytesIO(client.get(url).content)).convert("RGBA")
    assert {c for _n, c in default.getcolors(65536) if c[3]} != {(255, 0, 0, 255)}


def test_level3_image_palette_in_cache_key(sites, monkeypatch):  # noqa: F811
    from tests.test_map_radar import make_product

    monkeypatch.setattr(radar, "_archive_get", lambda url, params=None, detail="": type(
        "R", (), {"content": make_product()})())  # fmt: skip
    keys = []
    monkeypatch.setattr(radar, "cached_bytes", lambda key, ttl, produce: keys.append(key))
    added = palettes.add("Grey CC", "Product: CC\nColor: 0.2 0 0 0\nColor: 1.05 255 255 255")
    radar.level3_png("BMX_N0C_2026_12_01_01_34_49", palettes.get("RHO", added.id))
    radar.level3_png("BMX_N0C_2026_12_01_01_34_49")
    assert keys[0].endswith(added.id + added.version) and keys[2].endswith(":classic")


def test_builtin_matches_the_old_colours():
    values = np.array([5.0, 33.0, 64.0])
    assert (palettes.get("REF").colormap(values) == level3.ref_colormap(values)).all()


@ADMIN_URLS
def test_config_section_add_default_remove(admin_client):
    page = admin_client.get("/config/map/").content.decode()
    assert "Radar colours" in page and "NWS (radar.weather.gov)" in page
    upload = io.BytesIO(BV_KTS.encode())
    upload.name = "vel.pal"
    response = admin_client.post(
        "/config/map/radar-colours/", {"action": "add", "name": "Vivid", "file": upload}
    )
    assert response.status_code == 302 and "radar-colours" in response["Location"]
    added = [p for p in palettes.palettes("VEL") if p.name == "Vivid"][0]
    admin_client.post("/config/map/radar-colours/", {"action": "defaults", "default_VEL": added.id})
    assert palettes.get("VEL").id == added.id
    bad = admin_client.post(
        "/config/map/radar-colours/", {"action": "add", "name": "Bad", "text": "nope"}, follow=True
    )
    assert "Palette not added" in bad.content.decode()
    admin_client.post("/config/map/radar-colours/", {"action": "remove", "palette": added.id})
    assert palettes.get("VEL").id == "classic"


def test_home_map_config_has_palettes(client):
    assert '"radarPalettes"' in client.get("/").content.decode()
