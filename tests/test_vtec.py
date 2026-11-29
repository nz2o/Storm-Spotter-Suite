from datetime import UTC, datetime

from apps.alerts import vtec


def test_parses_continuing_event_with_unknown_begin():
    v = vtec.parse("/O.CON.KMOB.SU.Y.0007.000000T0000Z-261130T0900Z/")
    assert (v.action, v.office, v.wfo, v.phenomenon, v.significance, v.etn) == (
        "CON",
        "KMOB",
        "MOB",
        "SU",
        "Y",
        7,
    )
    assert v.begins is None
    assert v.ends == datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    assert v.event_key(2026) == "KMOB.SU.Y.0007.2026"
    assert not v.is_terminal


def test_terminal_actions_and_primary_selection():
    upg = vtec.parse("/O.UPG.KBMX.WS.A.0003.261201T0600Z-261202T0000Z/")
    new = vtec.parse("/O.NEW.KBMX.WS.W.0005.261201T0600Z-261202T0000Z/")
    assert upg.is_terminal and not new.is_terminal
    assert vtec.primary([upg, new]) == new
    assert vtec.primary([upg]) == upg
    assert vtec.primary([]) is None


def test_ignores_test_and_garbage_strings():
    values = ["/T.NEW.KBMX.TO.W.9999.261129T1800Z-261129T1830Z/", "nonsense", None]
    assert vtec.parse_all(values) == []


def test_iem_link_uses_canonical_query_form():
    v = vtec.parse("/O.NEW.KBMX.TO.W.0001.240101T0000Z-240101T0030Z/")
    assert v.iem_url(2024) == (
        "https://mesonet.agron.iastate.edu/vtec/?wfo=KBMX&phenomena=TO&significance=W"
        "&eventid=0001&year=2024"
    )
