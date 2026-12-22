"""Callsign checks against FCC ULS data (✅ / ❌ / ‼️) and the FCC-name note on profiles."""

from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.template import Context, Template
from django.utils import timezone

from apps.uls import config, verify
from apps.uls.models import Inactive, License

from .test_aprs_app import monitor  # noqa: F401  (fixture)
from .test_nets import person
from .test_uls import am, en, hd, load_bytes, make_zip

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fresh_cache():
    cache.clear()
    yield
    cache.clear()


def loaded(*services):
    for s in services:
        config.set_service_state(s, full_loaded_at=timezone.now().isoformat())


def lic(call, usi, service="amateur", expires=None, first="PAT", last="OP", name="", kind="I"):
    import uuid

    return License.objects.create(
        usi=usi, service=service, callsign=call, first_name=first, last_name=last,
        name=name or f"{last}, {first}", applicant_type=kind, operator_class="E",
        expires=expires or date.today() + timedelta(days=900), raw_key=uuid.uuid4(),
        loaded_at=timezone.now(),
    )  # fmt: skip


def gone(call, status, usi=99, service="amateur"):
    return Inactive.objects.create(
        callsign=call, service=service, status=status, usi=usi,
        last_action=date(2026, 3, 1), loaded_at=timezone.now(),
    )  # fmt: skip


# --- base callsign ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, want",
    [("kd4sam-9", "KD4SAM"), ("VE3/W4ABC", "W4ABC"), ("W4ABC/P", "W4ABC"),
     ("WRQB638/2", "WRQB638"), ("KAB1234", "KAB1234"), ("", ""), ("NOCALL", ""),
     ("W1AW", "W1AW"), ("K4", ""), ("KD4SAM B", "KD4SAM"), ("W4ABC  G", "W4ABC"),
     ("KD4SAM-B", "KD4SAM"), (" kd4sam  ", "KD4SAM"), ("KD4SAM/ID51", "KD4SAM")],
)  # fmt: skip
def test_base_callsign(text, want):
    assert verify.base(text) == want


# --- verdicts -----------------------------------------------------------------------------


def test_no_verdict_until_the_service_is_loaded():
    lic("KD4SAM", 1)
    assert verify.check("KD4SAM").state == ""
    assert verify.badge("KD4SAM") == ""


def test_active_expired_cancelled_flagged_and_unknown():
    loaded("amateur")
    lic("KD4SAM", 1)
    lic("KD4OLD", 2, expires=date.today() - timedelta(days=1))
    gone("N4CAN", "C", 3)
    gone("N4REV", "T", 4)
    gone("N4LEG", "L", 5)
    gone("N4TRM", "X", 6)
    got = verify.prime(["KD4SAM-9", "KD4OLD", "N4CAN", "N4REV", "N4LEG", "N4TRM", "W9ZZZ",
                        "WRQB638", "nothing"])  # fmt: skip
    assert got["KD4SAM-9"].state == "ok" and "Amateur Extra" in got["KD4SAM-9"].title
    assert got["KD4OLD"].state == "bad" and "expired" in got["KD4OLD"].title
    assert got["N4CAN"].state == "bad" and "cancelled" in got["N4CAN"].title
    assert got["N4REV"].state == "bad" and "terminated" in got["N4REV"].title
    assert got["N4LEG"].state == "flag" and got["N4LEG"].mark == "‼️"
    assert got["N4TRM"].state == "flag"
    assert got["W9ZZZ"].state == "bad" and got["W9ZZZ"].title == "No FCC license on record"
    assert got["WRQB638"].state == ""  # GMRS data not loaded: no verdict
    assert got["nothing"].state == ""


def test_gmrs_when_loaded():
    loaded("gmrs")
    lic("WRQB638", 7, service="gmrs")
    assert verify.check("WRQB638/2").state == "ok"
    assert verify.check("WRZZ999").state == "bad"
    assert verify.check("KD4SAM").state == ""  # amateur not loaded


def test_verdicts_are_cached():
    loaded("amateur")
    lic("KD4SAM", 1)
    assert verify.check("KD4SAM").state == "ok"
    License.objects.all().delete()
    assert verify.check("KD4SAM").state == "ok"  # cached for an hour
    cache.clear()
    assert verify.check("KD4SAM").state == "bad"


def test_filter_renders_the_mark():
    loaded("amateur")
    lic("KD4SAM", 1)
    gone("N4LEG", "L")
    html = Template("{{ a|cs_check }} {{ b|cs_check }} {{ c|cs_check }}").render(
        Context({"a": "KD4SAM", "b": "N4LEG", "c": ""})
    )
    assert 'class="cs-check cs-ok"' in html and "✅" in html
    assert 'class="cs-check cs-flag"' in html and "pending legal status" in html


# --- loading inactive licenses ------------------------------------------------------------


def test_full_load_keeps_the_latest_inactive_record_per_callsign():
    data = make_zip(
        [hd(1, "K4AAA"), hd(2, "K4BBB"), hd(3, "K4CCC"), hd(4, "N4EXP", status="E"),
         hd(5, "N4CAN", status="C"), hd(6, "K4AAA", status="C"), hd(7, "WQZ123", "C", "ZA")],
        [en(1, "K4AAA", "A", "1 St", "X", "TN", "37201"),
         en(2, "K4BBB", "B", "2 St", "X", "TN", "37201"),
         en(3, "K4CCC", "C", "3 St", "X", "TN", "37201")],
        [am(1, "K4AAA"), am(2, "K4BBB"), am(3, "K4CCC")],
    )  # fmt: skip
    load_bytes(data)
    rows = {r.callsign: r.status for r in Inactive.objects.all()}
    assert rows == {"N4EXP": "E", "N4CAN": "C"}  # K4AAA is active; GMRS isn't amateur


def test_daily_load_records_cancellations_and_clears_reinstatements():
    full = make_zip(
        [hd(1, "K4AAA"), hd(2, "K4BBB"), hd(3, "K4CCC"), hd(4, "N4EXP", status="E")],
        [en(1, "K4AAA", "A", "1 St", "X", "TN", "37201"),
         en(2, "K4BBB", "B", "2 St", "X", "TN", "37201"),
         en(3, "K4CCC", "C", "3 St", "X", "TN", "37201")],
        [am(1, "K4AAA"), am(2, "K4BBB"), am(3, "K4CCC")],
    )  # fmt: skip
    load_bytes(full)
    daily = make_zip(
        [hd(2, "K4BBB", status="C"), hd(8, "N4EXP")],
        [en(8, "N4EXP", "E", "4 St", "X", "TN", "37201")],
        [am(8, "N4EXP")],
    )  # fmt: skip
    load_bytes(daily, full=False)
    assert {r.callsign: r.status for r in Inactive.objects.all()} == {"K4BBB": "C"}
    assert License.objects.filter(callsign="N4EXP").exists()


# --- map endpoint -------------------------------------------------------------------------


def test_map_endpoint(client):
    loaded("amateur")
    lic("KD4SAM", 1)
    data = client.get("/map/callsigns/?c=KD4SAM-9,W9ZZZ,junk").json()
    assert data["KD4SAM-9"]["state"] == "ok" and data["KD4SAM-9"]["mark"] == "✅"
    assert data["W9ZZZ"]["state"] == "bad" and data["junk"] is None
    dstar = client.get("/map/callsigns/", {"c": "KD4SAM B,W4ABC  G"}).json()
    assert dstar["KD4SAM B"]["state"] == "ok"  # keys come back as sent, for the map's cache
    assert dstar["W4ABC  G"]["state"] == "bad"
    many = ",".join(f"W9A{chr(65 + i % 26)}{chr(65 + i // 26)}" for i in range(150))
    assert len(client.get("/map/callsigns/?c=" + many).json()) == verify_max()


def verify_max():
    from apps.uls.views import MAX_CHECKS

    return MAX_CHECKS


# --- the FCC name on a profile ------------------------------------------------------------


def lic_for(call, first, last, usi=1, **extra):
    return lic(call, usi, first=first, last=last, **extra)


@pytest.mark.parametrize(
    "registered, first, last, note",
    [("Sam Op", "SAM", "OP", ""), ("Samuel J. O'Brien", "SAMUEL", "OBRIEN", ""),
     ("José Núñez", "JOSE", "NUNEZ", ""), ("Bob Op", "ROBERT", "OP", "ROBERT OP"),
     ("Sam Smith", "SAM", "OP", "SAM OP"), ("Sam Van Buren", "SAM", "VAN BUREN", ""),
     ("Samantha Op", "SAM", "OP", "SAM OP")],
)  # fmt: skip
def test_name_mismatch(registered, first, last, note):
    assert verify.name_mismatch(lic_for("KD4SAM", first, last), registered) == note


def test_club_license_always_gives_its_name():
    club = lic("W4CLB", 3, first="", last="", name="BIRMINGHAM ARC", kind="B")
    assert verify.name_mismatch(club, "Sam Op") == "BIRMINGHAM ARC"


def test_profile_shows_the_fcc_name_when_it_differs(client):
    sam, viewer = person("sam", "KD4SAM"), person("vic", "KD4VIC")
    sam.gmrs_callsign = "WRQB638"
    sam.save()
    lic_for("KD4SAM", "ROBERT", "OP", usi=1)
    lic_for("WRQB638", "SAM", "OP", usi=2, service="gmrs")
    client.force_login(viewer)
    page = client.get(f"/people/{sam.pk}/").content.decode()
    assert "Name on the FCC license for" in page and "ROBERT OP" in page
    assert page.count("fcc-name-note") == 1  # the GMRS license matches
    License.objects.filter(callsign="KD4SAM").update(first_name="SAM")
    assert "fcc-name-note" not in client.get(f"/people/{sam.pk}/").content.decode()


# --- map marker badges --------------------------------------------------------------------


def test_flag_bad_marks_only_bad_and_flagged():
    loaded("amateur")
    lic("KD4SAM", 1)
    gone("N4LEG", "L")
    rows = [{"callsign": "KD4SAM-9"}, {"callsign": "W9ZZZ"}, {"callsign": "N4LEG"},
            {"callsign": ""}, {"callsign": "Net control"}]  # fmt: skip
    verify.flag_bad(rows)
    assert [r.get("cs", {}).get("state") for r in rows] == [None, "bad", "flag", None, None]
    assert rows[1]["cs"]["mark"] == "❌"


def test_aprs_feed_badges_people_not_objects(client, monitor):  # noqa: F811
    import respx

    from apps.aprs import config as aprs_config

    from .test_aprs_app import MON, station

    loaded("amateur")
    lic("KD4SAM", 1)
    aprs_config.save({"enabled": True, "who_shows": "all"})
    rows = [station("KD4SAM-9"), station("W9ZZZ-7"), station("NET-1", kind="object", owner="W9ZZZ")]
    with respx.mock() as mock:
        mock.get(f"{MON}/v1/stations").respond(json={"stations": rows, "truncated": False})
        data = client.get("/map/aprs/?bbox=-87.3,33.1,-86.2,34.0").json()
    got = {s["call"]: s.get("cs", {}).get("state") for s in data["stations"]}
    assert got == {"KD4SAM-9": None, "W9ZZZ-7": "bad", "NET-1": None}


def test_report_features_badge_unlicensed_reporters():
    from apps.core import mapdata

    from .test_nets import make_report

    loaded("amateur")
    make_report()  # reporter_callsign KD4PAT, not licensed here
    feature = mapdata.map_payload()["reports"]["features"][0]
    assert feature["properties"]["cs"]["state"] == "bad"
    lic("KD4PAT", 9)
    cache.clear()
    assert "cs" not in mapdata.map_payload()["reports"]["features"][0]["properties"]


# --- expiring soon ------------------------------------------------------------------------


def test_expiring_soon_shows_an_hourglass():
    loaded("amateur")
    lic("KD4SAM", 1, expires=date.today() + timedelta(days=12))
    lic("KD4FAR", 2, expires=date.today() + timedelta(days=45))
    lic("KD4NOW", 3, expires=date.today())
    got = verify.prime(["KD4SAM", "KD4FAR", "KD4NOW"])
    assert got["KD4SAM"].state == "soon" and got["KD4SAM"].mark == "⏳"
    assert "in 12 days" in got["KD4SAM"].title
    assert got["KD4FAR"].state == "ok"
    assert got["KD4NOW"].state == "soon" and "today" in got["KD4NOW"].title
    rows = [{"callsign": "KD4SAM"}]
    verify.flag_bad(rows)
    assert "cs" not in rows[0]  # still licensed: no map marker badge


@pytest.mark.urls("spotter.urls_admin")
def test_expiring_window_is_a_setting(admin_client):
    loaded("amateur")
    lic("KD4FAR", 2, expires=date.today() + timedelta(days=45))
    config.save(expiring_days=60)
    assert verify.check("KD4FAR").state == "soon"
    cache.clear()
    config.save(expiring_days=0)
    assert verify.check("KD4FAR").state == "ok"
    config.save(expiring_days=7)  # not a choice: back to the default
    assert config.get()["expiring_days"] == 30
    assert "Callsign checks" in admin_client.get("/config/uls/").content.decode()
    admin_client.post(
        "/config/uls/save/", {"enabled": "on", "amateur": "on", "expiring_days": "90"}
    )
    assert config.get()["expiring_days"] == 90
