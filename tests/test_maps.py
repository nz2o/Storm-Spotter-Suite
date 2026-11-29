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
