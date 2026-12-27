"""Map image tiles kept a week (owner request 2026-12-26: no needless outside calls)."""

import io

import pytest
import respx
import staticmap
from PIL import Image

from apps.slack import maps

TILES = "https://tiles.example.test/{z}/{x}/{y}.png"


def _png():
    buffer = io.BytesIO()
    Image.new("RGBA", (256, 256), (10, 20, 30, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_base_map_tiles_are_asked_for_once(monkeypatch):
    calls = []

    def fetch(self, url, **kwargs):
        calls.append(url)
        return 200, b"tile bytes"

    monkeypatch.setattr(staticmap.StaticMap, "get", fetch)
    url = "https://tile.openstreetmap.org/6/15/24.png"
    assert maps._map().get(url) == (200, b"tile bytes")
    assert maps._map().get(url) == (200, b"tile bytes")
    assert calls == [url]


def test_a_failed_tile_isnt_kept(monkeypatch):
    calls = []

    def fetch(self, url, **kwargs):
        calls.append(url)
        return 503, b"busy"

    monkeypatch.setattr(staticmap.StaticMap, "get", fetch)
    url = "https://tile.openstreetmap.org/6/15/25.png"
    assert maps._map().get(url) == (503, b"busy")
    assert maps._map().get(url) == (503, b"busy")
    assert len(calls) == 2


def _framed_map():
    static_map = maps._map(TILES)
    static_map.zoom, static_map.x_center, static_map.y_center = 6, 16.5, 25.5
    return static_map


@pytest.mark.parametrize("keep, expect_more", [(True, False), (False, True)])
def test_road_overlays_are_kept_and_radar_isnt(keep, expect_more):
    with respx.mock() as mock:
        route = mock.get(url__startswith="https://tiles.example.test/").respond(200, content=_png())
        assert maps._overlay_tiles(_framed_map(), TILES, keep=keep) is not None
        first = route.call_count
        assert first > 0
        layer = maps._overlay_tiles(_framed_map(), TILES, keep=keep)
    assert layer is not None and layer.getpixel((400, 250))[3] == 255
    assert (route.call_count > first) is expect_more
