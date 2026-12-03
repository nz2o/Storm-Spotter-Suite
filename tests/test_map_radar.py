"""Live map radar: Level III decoding (correlation coefficient), product/site choice,
endpoints."""

import bz2
import io
import struct
from datetime import UTC, datetime

import httpx
import pytest
from PIL import Image

from apps.alerts import level3, radar

pytestmark = pytest.mark.django_db
SITES = [
    {"id": "BMX", "name": "Birmingham", "lat": 33.172, "lon": -86.770},
    {"id": "HTX", "name": "Huntsville", "lat": 34.931, "lon": -86.083},
]


def make_product(
    n_radials=360, n_bins=40, level=250, when=datetime(2026, 12, 1, 1, 34, 49, tzinfo=UTC)
):
    """A minimal N0C (161) file: WMO header, message header, PDB, bzip2'd packet 16."""
    days = (when.date() - datetime(1970, 1, 1).date()).days + 1
    secs = when.hour * 3600 + when.minute * 60 + when.second
    packet = struct.pack(">7h", 16, 0, n_bins, 0, 0, 999, n_radials)
    for i in range(n_radials):
        row = bytes([0, 1] + [level] * (n_bins - 2))  # gate 0 no data, gate 1 range folded
        packet += struct.pack(">3h", n_bins, i * 10, 10) + row
    layer = struct.pack(">hi", -1, len(packet)) + packet
    symbology = struct.pack(">hhih", -1, 1, 10 + len(layer), 1) + layer
    pdb = bytearray(102)
    struct.pack_into(">h", pdb, 0, -1)
    struct.pack_into(">i", pdb, 2, 33172)
    struct.pack_into(">i", pdb, 6, -86770)
    hw = lambda n, fmt, value: struct.pack_into(fmt, pdb, (n - 10) * 2, value)  # noqa: E731
    hw(16, ">h", 161)
    hw(21, ">h", days)
    hw(22, ">I", secs)
    hw(30, ">h", 5)
    hw(31, ">f", 300.0)
    hw(33, ">f", -60.5)
    hw(37, ">h", 2)
    hw(51, ">h", 1)
    header = struct.pack(">hhiihhh", 161, days, secs, 0, 0, 0, 3)
    wmo = b"SDUS84 KBMX 010134\r\r\nN0CBMX\r\r\n"
    return wmo + header + bytes(pdb) + bz2.compress(symbology)


def test_parse_and_values():
    product = level3.parse(make_product())
    assert product.code == 161 and (product.lat, product.lon) == (33.172, -86.77)
    assert product.scan_time == datetime(2026, 12, 1, 1, 34, 49, tzinfo=UTC)
    assert product.elevation == 0.5 and product.gate_m == 250.0
    assert product.levels.shape == (360, 40)
    values = product.values()
    assert values[0, 0] != values[0, 0]  # NaN: below threshold
    assert values[0, 1] != values[0, 1]  # NaN: range folded
    assert abs(values[0, 5] - (250 + 60.5) / 300) < 1e-6


def test_render_draws_the_scan_and_leaves_the_rest_clear():
    product = level3.parse(make_product(n_bins=400))
    png = level3.render(product, level3.cc_colormap, size=200)
    image = Image.open(io.BytesIO(png))
    assert image.size == (200, 200) and image.mode == "RGBA"
    assert image.getpixel((100, 60))[3] == 255  # 40 px north = within the 100 km scan
    assert image.getpixel((2, 2))[3] == 0  # corner: outside the scan's circle
    south, west, north, east = level3.bounds(product)
    assert south < 33.172 < north and west < -86.77 < east


def test_not_level3():
    with pytest.raises(level3.Level3Error):
        level3.parse(b"hello" * 40)


@pytest.fixture
def sites(monkeypatch):
    # No Redis caching between tests.
    monkeypatch.setattr(radar, "cached_json", lambda key, ttl, produce: produce())
    monkeypatch.setattr(radar, "cached_bytes", lambda key, ttl, produce: produce())
    monkeypatch.setattr(radar, "radar_sites", lambda: SITES)
    monkeypatch.setattr(radar, "_latest_scan", lambda site, product, now: "2026-12-01T01:30:00Z")
    monkeypatch.setattr(radar, "_mosaic_time", lambda: "2026-12-01T01:35:00Z")


def test_map_radar_tiles(sites, settings):
    settings.RADAR_TILE_BASE = "https://tiles.example"
    mosaic = radar.map_radar("mosaic")
    assert mosaic["kind"] == "tiles" and "nexrad-n0q-900913/{z}/{x}/{y}.png?t=" in mosaic["url"]
    srv = radar.map_radar("N0S", "bmx")
    assert srv["url"].startswith("https://tiles.example/ridge::BMX-N0S-0/{z}/{x}/{y}.png")
    assert srv["caption"] == "KBMX storm-relative velocity 01:30Z (19:30 CST)"  # no request zone
    assert radar.map_radar("N0S", None) == {"error": "Pick a radar site."}
    assert radar.map_radar("N0S", "ZZZ") == {"error": "Pick a radar site."}  # not a NEXRAD
    assert radar.map_radar("N0S", "BM'X")["error"]
    assert "Unknown" in radar.map_radar("XYZ")["error"]


def test_map_radar_correlation_coefficient(sites, monkeypatch, settings):
    settings.LEVEL3_ARCHIVE_BASE = "https://archive.example"
    raw = make_product()
    listing = (
        "<ListBucketResult><Key>BMX_N0C_2026_12_01_01_25_00</Key>"
        "<Key>BMX_N0C_2026_12_01_01_34_49</Key></ListBucketResult>"
    )
    calls = []

    def fake_get(url, params=None):
        calls.append((url, params))
        if params:
            return httpx.Response(200, text=listing, request=httpx.Request("GET", url))
        return httpx.Response(200, content=raw, request=httpx.Request("GET", url))

    monkeypatch.setattr(radar, "_archive_get", fake_get)
    now = datetime(2026, 12, 1, 1, 40, tzinfo=UTC)
    info = radar.map_radar("N0C", "BMX", now=now)
    assert info["kind"] == "image", info
    assert info["url"] == "/map/radar/image/BMX_N0C_2026_12_01_01_34_49.png"
    assert info["caption"] == "KBMX correlation coefficient 01:34Z (19:34 CST)"
    assert info["scale"][0][0] == 0.2 and info["scale"][-1][0] == 1.05
    (south, west), (north, east) = info["bounds"]
    assert south < 33.172 < north
    prefixes = [c[1]["prefix"] for c in calls if c[1]]
    assert "BMX_N0C_2026_12_01" in prefixes  # today, plus yesterday within 2 h of midnight

    # Old scans only (site down): no image, a message instead.
    stale = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
    assert "No recent" in radar.map_radar("N0C", "BMX", now=stale)["error"]


def test_endpoints(client, sites, monkeypatch):
    assert client.get("/map/radar/?product=mosaic").json()["kind"] == "tiles"
    assert client.get("/map/radar/?product=nope").status_code == 400
    assert client.get("/map/radar/?product=N0S").json()["error"] == "Pick a radar site."
    assert client.get("/map/radar/sites/").json()["sites"][0]["id"] == "BMX"
    assert client.get("/map/radar/image/..%2Fetc.png").status_code == 404
    assert client.get("/map/radar/image/BMX_N0C_bad.png").status_code == 404
    monkeypatch.setattr(radar, "level3_png", lambda key: (b"\x89PNG", {}))
    response = client.get("/map/radar/image/BMX_N0C_2026_12_01_01_34_49.png")
    assert response.status_code == 200 and response["Content-Type"] == "image/png"


def test_home_map_config_lists_products(client):
    html = client.get("/").content.decode()
    for label in ("Storm-relative velocity", "Correlation coefficient", "/map/radar/sites/"):
        assert label in html
