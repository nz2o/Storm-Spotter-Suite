"""Our APRS parser (FR-167, FR-172) and station classification (FR-171). No database."""

import pytest

from apps.aprsmon.classify import station_kind
from apps.aprsmon.parse import parse


def test_uncompressed_position_internet():
    p = parse("N0CALL>APRS,TCPIP*,qAC,T2TEST:!4903.50N/07201.75W-Test 001234")
    assert p.kind == "position" and p.source == "N0CALL"
    assert (p.lat, p.lon) == (49.058333, -72.029167)
    assert p.symbol_table + p.symbol_code == "/-" and p.comment == "Test 001234"
    assert not p.via_rf and p.igate == ""
    assert station_kind(p) == "fixed"


def test_compressed_position_heard_on_rf():
    # APRS 1.0.1's example: 49°30'N 72°45'W, course 88, speed 36.2 kt.
    p = parse("KD4SAM-9>APDR16,WIDE1-1,qAR,KJ4ERJ-10:=/5L!!<*e7>7P[ mobile")
    assert (round(p.lat, 4), round(p.lon, 4)) == (49.5, -72.75)
    assert p.course == 88 and p.speed_kt == 36.2
    assert p.via_rf and p.igate == "KJ4ERJ-10"
    assert p.device == "APRSdroid" and station_kind(p) == "moving"


def test_mic_e():
    # The spec's information field: 112°07.74'W, 20 kt, course 251, a jeep; destination
    # S32UVT = 33°25.64'N, longitude offset +100, west, message bits 1-0-0 (Returning).
    p = parse('K4ABC-9>S32UVT,WIDE1-1,qAR,W4XYZ-1:`(_fn"Oj/>146.940MHz T100 -060 Hi=')
    assert p.kind == "mic_e"
    assert (p.lat, p.lon) == (33.427333, -112.129)
    assert p.speed_kt == 20 and p.course == 251 and p.symbol_table + p.symbol_code == "/j"
    assert p.mice_status == "Returning"
    assert p.device == "Kenwood TH-D72"  # ">" prefix, "=" suffix
    assert (p.freq, p.tone, p.offset_khz, p.comment) == ("146.940", "T100", -600, "Hi")


@pytest.mark.parametrize(
    ("dest", "status"),
    [("PPPUVT", "Off Duty"), ("PP2UVT", "En Route"), ("P2PUVT", "In Service"),
     ("2PPUVT", "Committed"), ("2P2UVT", "Special"), ("22PUVT", "Priority"),
     ("222UVT", "Emergency"), ("AA2UVT", "Custom 1")],
)  # fmt: skip
def test_mic_e_status(dest, status):
    assert parse(f'K4ABC>{dest},qAR,W4X:`(_fn"Oj/').mice_status == status


def test_mic_e_yaesu_and_altitude():
    p = parse('K4ABC-7>S32UVT,qAR,W4X:`(_fn"Oj/`"4V}_%')
    assert p.device == "Yaesu FTM-400DR" and p.altitude_ft is not None


def test_object_and_item():
    p = parse(
        "W4REP>APRS,qAC,T2:;146.88-AL*111111z3326.00N/08648.00Wr146.880MHz T088 -060 Shelby ARC"
    )
    assert p.kind == "object" and p.object_name == "146.88-AL" and not p.killed
    assert p.station == "146.88-AL" and (p.freq, p.tone, p.offset_khz) == ("146.880", "T088", -600)
    assert p.comment == "Shelby ARC" and station_kind(p) == "object"
    killed = parse("W4REP>APRS,qAC,T2:;146.88-AL_111111z3326.00N/08648.00Wr")
    assert killed.killed
    item = parse("W4REP>APRS,qAC,T2:)AID#2!4903.50N/07201.75WA")
    assert item.kind == "item" and item.object_name == "AID#2"


def test_weather_status_message_bulletin_telemetry():
    wx = parse("CW1234>APRS,TCPXX*,qAX,CWOP-1:@141200z3330.00N/08645.00W_270/005g010t045h80")
    assert wx.kind == "weather" and station_kind(wx) == "weather" and wx.has_position
    assert parse("K4A>APRS,qAR,W4X:_10090556c220s004g005t077").kind == "weather"
    status = parse("K4A>APRS,qAR,W4X:>On duty at EOC")
    assert status.kind == "status" and status.text == "On duty at EOC"
    msg = parse("K4A>APRS,qAR,W4X::K4NWS    :Trees down Hwy 31{12")
    assert (msg.kind, msg.addressee, msg.text, msg.msgno) == (
        "message", "K4NWS", "Trees down Hwy 31", "12",
    )  # fmt: skip
    assert parse("K4A>APRS,qAR,W4X::BLN1ARES :Net tonight").kind == "bulletin"
    assert parse("K4A>APRS,qAR,W4X::K4A      :PARM.Battery,Temp").kind == "telemetry"
    assert parse("K4A>APRS,qAR,W4X:T#005,199,000,255,073,123,01101001").kind == "telemetry"


def test_other_types_and_invalid():
    assert parse("K4A>APRS,qAR,W4X:?APRS?").kind == "query"
    assert parse("K4A>APRS,qAR,W4X:<IGATE,MSG_CNT=1").kind == "capabilities"
    assert parse("K4A>APRS,qAR,W4X:{Q1qwerty").kind == "user_defined"
    assert parse("garbage line").kind == "invalid"
    assert parse("K4A>APRS,qAR,W4X:!99xx.xxN/07201.75W-").kind == "invalid"
    nmea = parse(
        "K4A>APRS,qAR,W4X:$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A"
    )
    assert nmea.kind == "nmea" and nmea.lat == 48.1173


def test_third_party_and_ambiguity_and_extensions():
    p = parse("W4GATE>APRS,TCPIP*,qAC,T2:}K4XYZ>APRS,TCPIP,W4GATE*:!3330.00N/08645.00W>hi")
    assert p.source == "K4XYZ" and p.kind == "position" and not p.via_rf
    amb = parse("K4A>APRS,qAR,W4X:!49  .  N/072  .  W-ambiguous")
    assert amb.ambiguity == 4 and (amb.lat, amb.lon) == (49.0, -72.0)
    ext = parse("K4A>APRS,qAR,W4X:!4903.50N/07201.75W>090/045/A=001234 going north")
    assert (ext.course, ext.speed_kt, ext.altitude_ft, ext.comment) == (
        90, 45.0, 1234, "going north",
    )  # fmt: skip
    digi = parse("K4A>APRS,qAR,W4X:!4903.50N/07201.75W#PHG5360 WIDE2-2 |!!!!|")
    assert digi.phg == "5360" and digi.comment == "WIDE2-2" and station_kind(digi) == "digipeater"
    gate = parse("K4A>APRS,qAR,W4X:!4903.50N\\07201.75W&igate")
    assert station_kind(gate) == "igate"
