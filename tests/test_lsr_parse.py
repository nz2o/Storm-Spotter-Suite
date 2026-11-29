from datetime import UTC, datetime
from decimal import Decimal

from apps.alerts.lsr import parse_lsr
from tests.conftest import load_fixture


def test_parses_real_oun_product():
    reports = parse_lsr(load_fixture("nws/lsr_OUN.json")["productText"])
    assert len(reports) == 5
    first = reports[0]
    assert first.event_type == "Non-Tstm Wnd Gst"
    assert first.location == "4 SE Frederick"
    assert (first.county, first.state, first.source) == ("Tillman", "OK", "ASOS/AWOS")
    assert (first.magnitude, first.magnitude_units, first.magnitude_qualifier) == (
        Decimal("61"),
        "MPH",
        "M",
    )
    assert (first.lat, first.lon) == (34.34, -98.98)
    # 0420 AM CST -> 10:20 UTC
    assert first.event_at == datetime(2026, 11, 29, 10, 20, tzinfo=UTC)
    assert "KFDR" in first.remarks
    assert reports[2].state == "TX"
    assert reports[3].source == "Mesonet"


def test_hail_with_estimated_inches_and_daylight_time():
    text = """
NWS Birmingham AL
705 PM CDT Mon May 04 2026

..TIME...   ...EVENT...      ...CITY LOCATION...     ...LAT.LON...
..DATE...   ....MAG....      ..COUNTY LOCATION..ST.. ...SOURCE....
            ..REMARKS..

0650 PM     Hail             2 N Pelham               33.31N 86.81W
05/04/2026  E1.75 INCH       Shelby             AL   Trained Spotter

            Golf ball size hail.

&&
"""
    (report,) = parse_lsr(text)
    assert report.event_type == "Hail"
    assert (report.magnitude, report.magnitude_units, report.magnitude_qualifier) == (
        Decimal("1.75"),
        "INCH",
        "E",
    )
    assert report.event_at == datetime(2026, 5, 4, 23, 50, tzinfo=UTC)  # 6:50 PM CDT
    assert report.remarks == "Golf ball size hail."
