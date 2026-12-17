"""Live map radar: Level III decoding (correlation coefficient), product/site choice,
endpoints."""

import bz2
import io
import struct
from datetime import UTC, datetime

import httpx
import numpy as np
import pytest
from PIL import Image

from apps.alerts import level2, level3, radar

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
    monkeypatch.setattr(radar, "_latest_scan", lambda site, product, now: "2026-12-01T01:36:00Z")
    monkeypatch.setattr(radar, "_mosaic_time", lambda: "2026-12-01T01:35:00Z")
    monkeypatch.setattr(radar, "_noaa_time", lambda ws, layer: "2026-12-01T01:37:00Z")
    monkeypatch.setattr(radar, "l2_latest", lambda site, moment, now=None, max_age=None: None)
    monkeypatch.setattr(radar, "radar_timing", lambda site, now=None: None)


NOW = datetime(2026, 12, 1, 1, 40, tzinfo=UTC)


def test_map_radar_tiles(sites, settings):
    settings.RADAR_TILE_BASE = "https://tiles.example"
    mosaic = radar.map_radar("mosaic", now=NOW)
    assert mosaic["kind"] == "tiles" and "nexrad-n0q-900913/{z}/{x}/{y}.png?t=" in mosaic["url"]
    srv = radar.map_radar("N0S", "bmx", now=NOW)
    assert srv["url"].startswith("https://tiles.example/ridge::BMX-N0S-0/{z}/{x}/{y}.png")
    # No request zone here: UTC and the site's local time.
    assert srv["caption"] == "KBMX storm-relative velocity 01:36Z (19:36 CST)"
    assert srv["sourceLabel"] == "Level III · Iowa Environmental Mesonet · its own colours"
    assert srv["scan"] == "2026-12-01T01:36:00Z"  # the map shows its age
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

    monkeypatch.setattr(
        radar, "_archive_get", lambda url, params=None, detail="": fake_get(url, params)
    )
    now = datetime(2026, 12, 1, 1, 40, tzinfo=UTC)
    info = radar.map_radar("N0C", "BMX", now=now)  # no Level II: the Level III file
    assert info["kind"] == "image", info
    assert info["url"] == "/map/radar/image/BMX_N0C_2026_12_01_01_34_49.png"
    assert info["caption"] == ("KBMX correlation coefficient 01:34Z (19:34 CST)")
    assert info["scale"][0][0] == 0.2 and info["scale"][-1][0] == 1.05
    (south, west), (north, east) = info["bounds"]
    assert south < 33.172 < north
    prefixes = [c[1]["prefix"] for c in calls if c[1]]
    assert "BMX_N0C_2026_12_01" in prefixes  # today, plus yesterday within 2 h of midnight

    # Old scans only (site down): no image, a message instead.
    stale = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
    assert radar.map_radar("N0C", "BMX", now=stale)["error"] == (
        "No current correlation coefficient from KBMX from any source just now."
    )


def test_endpoints(client, sites, monkeypatch):
    monkeypatch.setattr(radar, "_iem_mosaic_ok", lambda now, max_age=None: True)
    assert client.get("/map/radar/?product=mosaic").json()["kind"] == "tiles"
    assert client.get("/map/radar/?product=nope").status_code == 400
    assert client.get("/map/radar/?product=N0S").json()["error"] == "Pick a radar site."
    assert client.get("/map/radar/sites/").json()["sites"][0]["id"] == "BMX"
    assert client.get("/map/radar/image/..%2Fetc.png").status_code == 404
    assert client.get("/map/radar/image/BMX_N0C_bad.png").status_code == 404
    monkeypatch.setattr(radar, "level3_png", lambda key, palette=None: (b"\x89PNG", {}))
    response = client.get("/map/radar/image/BMX_N0C_2026_12_01_01_34_49.png")
    assert response.status_code == 200 and response["Content-Type"] == "image/png"


def test_home_map_config_lists_products(client):
    html = client.get("/").content.decode()
    for label in ("Storm-relative velocity", "Correlation coefficient", "/map/radar/sites/"):
        assert label in html


# --- sources: Level II first, Level III after -----------------------------------------------


def l2_sweep(moment_scale=2.0, offset=66.0, n=720, gates=400, level=150):
    product = level3.RadialProduct(
        code=0, lat=33.172, lon=-86.770, scan_time=datetime(2026, 12, 1, 1, 38, 5, tzinfo=UTC),
        elevation=0.5, scale=moment_scale, offset=offset, leading_flags=2, first_bin=8,
        gate_m=250.0, azimuths=np.arange(n, dtype=np.float32) * (360 / n),
        widths=np.full(n, 360 / n, dtype=np.float32),
        levels=np.full((n, gates), level, dtype=np.uint8),
    )  # fmt: skip
    return product


def test_level2_is_preferred(sites, monkeypatch):
    monkeypatch.setattr(
        radar,
        "l2_latest",
        lambda site, moment, now=None, max_age=None: ("20261201-013805", l2_sweep(), "real-time"),
    )
    info = radar.map_radar("N0B", "BMX", now=NOW)
    assert info["source"] == "l2" and info["kind"] == "tiles"
    assert info["url"] == "/map/radar/l2/BMX/20261201-013805/REF/{z}/{x}/{y}.png"
    assert info["caption"] == "KBMX reflectivity 0.5° 01:38Z (19:38 CST)"
    assert info["sourceLabel"] == "Level II · NOAA real-time feed"
    assert info["scan"] == "2026-12-01T01:38:05Z"
    assert info["scale"][0][0] == 5  # dBZ colour bar
    velocity = radar.map_radar("N0U", "BMX", now=NOW)
    assert velocity["url"].endswith("/VEL/{z}/{x}/{y}.png")
    # Storm-relative velocity stays Level III (IEM) while IEM is current.
    assert radar.map_radar("N0S", "BMX", now=NOW)["source"] == "iem"
    # Choosing a source puts it first.
    assert radar.map_radar("N0B", "BMX", now=NOW, source="iem")["source"] == "iem"


def test_level3_when_level2_isnt_there_and_noaa_when_iem_is_behind(sites, monkeypatch):
    assert radar.map_radar("N0B", "BMX", now=NOW)["source"] == "iem"  # no Level II
    later = datetime(2026, 12, 1, 1, 55, tzinfo=UTC)  # IEM's 01:36 scan is over 7 min old
    monkeypatch.setattr(radar, "_noaa_time", lambda ws, layer: "2026-12-01T01:52:00Z")
    info = radar.map_radar("N0S", "BMX", now=later)
    assert info["kind"] == "wms" and info["source"] == "noaa"
    assert info["url"].endswith("/kbmx/ows") and info["layers"] == "kbmx_sr_bvel"
    assert info["time"] == "2026-12-01T01:52:00Z"
    assert "base velocity (storm-relative not available)" in info["caption"]
    mosaic = radar.map_radar("mosaic", now=later)
    assert mosaic["layers"] == "conus_bref_qcd" and "MRMS" in mosaic["caption"]
    assert mosaic["sourceLabel"] == "MRMS · NOAA / NWS GeoServer"
    # A chosen source with nothing current says so.
    chosen = radar.map_radar("N0B", "BMX", now=later, source="l2")
    assert (
        chosen["source"] == "noaa" and "Level II (NOAA real-time) has nothing" in chosen["caption"]
    )


def test_nothing_fresh_shows_the_newest_with_its_age(sites, monkeypatch):
    # Clear air: every source's newest scan is 12 minutes old.
    monkeypatch.setattr(radar, "_noaa_time", lambda ws, layer: "2026-12-01T01:36:00Z")
    later = datetime(2026, 12, 1, 1, 48, tzinfo=UTC)
    info = radar.map_radar("N0B", "BMX", now=later)
    assert info["source"] == "iem" and info["stale"] is True  # first in order, still usable
    assert info["caption"].endswith("— 12 min old, no newer scan from any source")
    # Over half an hour old everywhere: nothing.
    gone = datetime(2026, 12, 1, 2, 30, tzinfo=UTC)
    assert "No current" in radar.map_radar("N0B", "BMX", now=gone)["error"]


def test_next_scan_follows_the_radar_mode(sites, monkeypatch):
    timing = {"vcp": 212, "mode": "severe weather", "interval": 270,
              "start": "2026-12-01T01:38:05Z"}  # fmt: skip
    monkeypatch.setattr(radar, "radar_timing", lambda site, now=None: timing)
    monkeypatch.setattr(
        radar, "l2_latest",
        lambda site, moment, now=None, max_age=None: ("20261201-013805", l2_sweep(), "real-time"),
    )  # fmt: skip
    info = radar.map_radar("N0B", "BMX", now=NOW)
    # Shown: the 01:38:05 volume. Next volume 270 s later, its lowest tilt ~75 s after that.
    assert info["nextScan"] == "2026-12-01T01:43:50Z"
    assert info["mode"] == "VCP 212 · severe weather"
    # IEM shows an older volume (01:36) while 01:38:05 has started: that one is next.
    iem = radar.map_radar("N0S", "BMX", now=NOW)
    assert iem["source"] == "iem" and iem["nextScan"] == "2026-12-01T01:40:35Z"
    # Mosaic: IEM every 5 min plus ~2 min processing.
    assert radar.map_radar("mosaic", now=NOW)["nextScan"] == "2026-12-01T01:42:00Z"


def test_radar_timing_from_level2_volumes(monkeypatch):
    monkeypatch.setattr(radar, "cached_json", lambda key, ttl, produce: produce())
    volumes = [
        {"stamp": "20261201-013805", "keys": ["KBMX/5/20261201-013805-001-S"]},
        {"stamp": "20261201-013330", "keys": []},
    ]
    monkeypatch.setattr(radar, "l2_volumes", lambda site, now=None: volumes)
    start = b"".join(
        [bytes(12), struct.pack(">HBBHHIHH", 1208, 0, 5, 0, 0, 0, 1, 1),
         struct.pack(">HHH", 540, 2, 35), bytes(2432 - 12 - 16 - 6)]
    )  # fmt: skip
    raw = b"AR2V0006.001" + bytes(12)
    record = bz2.compress(start)
    raw += struct.pack(">i", len(record)) + record

    def fake_get(url, params=None, detail=""):
        return httpx.Response(200, content=raw, request=httpx.Request("GET", url))

    monkeypatch.setattr(radar, "_archive_get", fake_get)
    timing = radar.radar_timing("BMX", datetime(2026, 12, 1, 1, 40, tzinfo=UTC))
    assert timing == {"vcp": 35, "mode": "clear air", "interval": 275,
                      "start": "2026-12-01T01:38:05Z"}  # fmt: skip


def test_level2_tile_endpoint(client, sites, monkeypatch):
    monkeypatch.setattr(radar, "l2_cached_sweep", lambda site, stamp, moment: l2_sweep())
    # z=8 tile over Birmingham.
    response = client.get("/map/radar/l2/BMX/20261201-013805/REF/8/66/102.png")
    assert response.status_code == 200 and response["Content-Type"] == "image/png"
    tile = Image.open(io.BytesIO(response.content))
    assert tile.size == (256, 256) and tile.getextrema()[3][1] == 255  # some radar drawn
    far = client.get("/map/radar/l2/BMX/20261201-013805/REF/8/10/10.png")
    assert Image.open(io.BytesIO(far.content)).size == (1, 1)  # nowhere near: empty
    assert client.get("/map/radar/l2/BMX/bad/REF/8/66/102.png").status_code == 404
    assert client.get("/map/radar/l2/BMX/20261201-013805/XYZ/8/66/104.png").status_code == 404
    assert client.get("/map/radar/l2/BMX/20261201-013805/REF/8/999/102.png").status_code == 404
    monkeypatch.setattr(radar, "l2_cached_sweep", lambda site, stamp, moment: None)
    assert client.get("/map/radar/l2/BMX/20261201-013805/REF/8/66/102.png").status_code == 404


# --- Level II decoding --------------------------------------------------------------------


def msg31(azimuth, status, elev_num, moments, when=datetime(2026, 12, 1, 1, 38, 5, tzinfo=UTC)):
    """One Message 31 radial (CTM + header + body) with a VOL block and moment blocks."""
    days = (when.date() - datetime(1970, 1, 1).date()).days + 1
    ms = (when.hour * 3600 + when.minute * 60 + when.second) * 1000
    vol = b"RVOL" + struct.pack(">HBBff", 44, 1, 0, 33.172, -86.770) + bytes(24)
    blocks = [vol]
    for name, word, values in moments:
        data = np.array(values, dtype=">u2" if word == 16 else np.uint8).tobytes()
        header = (
            b"D"
            + name.encode()
            + struct.pack(">IHHHhhBBff", 0, len(values), 2125, 250, 0, 0, 0, word, 2.0, 66.0)
        )
        blocks.append(header + data)
    count = len(blocks)
    fixed = 32 + 4 * count
    pointers, pos = [], fixed
    for block in blocks:
        pointers.append(pos)
        pos += len(block)
    body = (
        b"KBMX" + struct.pack(">IHHfBBHBBBBfBBH", ms, days, 1, azimuth, 0, 0, pos, 1, status,
                              elev_num, 0, 0.5, 0, 0, count)
        + struct.pack(f">{count}I", *pointers) + b"".join(blocks)
    )  # fmt: skip
    header = struct.pack(">HBBHHIHH", (16 + len(body)) // 2, 0, 31, 0, days, ms, 1, 1)
    return bytes(12) + header + body + (b"\0" if len(body) % 2 else b"")


def chunk(messages, volume_header=False):
    record = bz2.compress(b"".join(messages))
    raw = struct.pack(">i", len(record)) + record
    return (b"AR2V0006.001" + bytes(12) if volume_header else b"") + raw


def test_level2_lowest_sweep_from_chunks():
    radials = []
    for i in range(720):
        status = 0 if i == 0 else 2 if i == 719 else 1
        radials.append(msg31(i * 0.5 + 0.25, status, 1, [("REF", 8, [0, 1] + [150] * 98),
                                                          ("ZDR", 16, [300] * 100)]))  # fmt: skip
    first, second = chunk(radials[:400], volume_header=True), chunk(radials[400:])
    assert level2.lowest_sweep([first], "REF") is None  # cut not finished yet
    sweep = level2.lowest_sweep([first, second], "REF")
    assert sweep.levels.shape == (720, 100) and sweep.gate_m == 250.0 and sweep.first_bin == 8
    assert (round(sweep.lat, 3), round(sweep.lon, 3)) == (33.172, -86.77)
    assert sweep.scan_time == datetime(2026, 12, 1, 1, 38, 5, tzinfo=UTC)
    values = sweep.values()
    assert values[0, 0] != values[0, 0] and values[0, 1] != values[0, 1]  # flags -> NaN
    assert values[0, 2] == (150 - 66) / 2  # 42 dBZ
    assert abs(sweep.azimuths[0] - 0.0) < 1e-6  # centre 0.25° minus half a 0.5° radial
    zdr = level2.lowest_sweep([first, second], "ZDR")
    assert zdr.levels.dtype == np.uint16 and zdr.values()[0, 0] == (300 - 66) / 2
    assert level2.lowest_sweep([first, second], "VEL") is None  # not in this cut
    again = level2.loads(level2.dumps(sweep))
    assert (again.levels == sweep.levels).all() and again.scan_time == sweep.scan_time
    png = level3.render(sweep, level3.ref_colormap, size=64)
    assert Image.open(io.BytesIO(png)).getextrema()[3][1] == 255
