"""Alert map styling (FR-88): official NWS hazard colours and line/shading rules."""

from apps.slack import maps


def test_official_nws_colour_table_loaded():
    colors = maps.hazard_colors()
    assert len(colors) == 111
    assert colors["tornado warning"]["hex"] == "#FF0000"
    assert colors["severe thunderstorm warning"]["hex"] == "#FFA500"
    assert colors["flash flood warning"]["hex"] == "#8B0000"
    assert colors["tornado watch"]["hex"] == "#FFFF00"
    assert colors["special weather statement"]["hex"] == "#FFE4B5"
    assert colors["tornado warning"]["priority"] < colors["tornado watch"]["priority"]


def test_storm_based_warning_is_a_bold_outline_with_light_fill():
    style = maps.hazard_style("Tornado Warning", storm_based=True)
    assert (style.outline, style.fill, style.dashed) == ("#FF0000", "#FF000033", False)
    assert style.width >= 4


def test_watch_is_dashed_with_medium_fill():
    style = maps.hazard_style("Severe Thunderstorm Watch", storm_based=False)
    assert style.dashed and style.outline == "#DB7093" and style.fill == "#DB709355"


def test_zone_based_product_is_shaded_with_thin_outline():
    style = maps.hazard_style("Wind Advisory", storm_based=False)
    assert style.fill == "#D2B48C77" and style.width <= 2 and not style.dashed


def test_unknown_event_and_case_insensitive_lookup():
    assert maps.hazard_style("Brand New Hazard Type", False).outline == maps.DEFAULT_HAZARD_HEX
    assert maps.hazard_style("TORNADO WARNING", True).outline == "#FF0000"


def test_dashes_split_a_line_into_dash_segments():
    segments = maps._dashes([(0, 0), (100, 0)], dash=10, gap=5)
    assert len(segments) == 7  # 0-10, 15-25, ... 90-100
    assert segments[0][0] == (0, 0) and segments[0][-1] == (10.0, 0.0)
    assert segments[1][0] == (15.0, 0.0)


def _tile_png():
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (256, 256), "#808080").save(buffer, format="PNG")
    return buffer.getvalue()


def test_tile_failures_are_one_log_line_not_a_print_each(monkeypatch, caplog, capsys):
    """staticmap prints "request failed" per tile; under Celery each became a warning."""
    import logging

    import staticmap

    png, seen = _tile_png(), set()

    def flaky(self, url, **kwargs):  # every tile fails once, then loads
        if url in seen:
            return 200, png
        seen.add(url)
        raise TimeoutError("read timed out")

    monkeypatch.setattr(staticmap.StaticMap, "get", flaky)
    static_map = maps._map("https://tiles.example.test/{z}/{x}/{y}.png")
    static_map.add_marker(staticmap.CircleMarker((-86.8, 33.5), "#FFFFFF", 10))
    with caplog.at_level(logging.INFO, logger="apps.slack.maps"):
        image = maps._render(static_map, zoom=8)
    assert image.size == (maps.WIDTH, maps.HEIGHT)
    assert "request failed" not in capsys.readouterr().out
    lines = [r for r in caplog.records if r.name == "apps.slack.maps"]
    assert len(lines) == 1 and lines[0].levelno == logging.INFO
    assert "tiles.example.test failed (loaded on retry)" in lines[0].getMessage()


def test_tiles_that_never_load_raise_for_the_fallback(monkeypatch, caplog, capsys):
    import logging

    import pytest
    import staticmap

    def down(self, url, **kwargs):
        return 503, b""

    monkeypatch.setattr(staticmap.StaticMap, "get", down)
    static_map = maps._map("https://tiles.example.test/{z}/{x}/{y}.png")
    static_map.add_marker(staticmap.CircleMarker((-86.8, 33.5), "#FFFFFF", 10))
    with caplog.at_level(logging.INFO, logger="apps.slack.maps"), pytest.raises(RuntimeError):
        maps._render(static_map, zoom=8)
    assert capsys.readouterr().out == ""
    assert "(gave up)" in caplog.text
