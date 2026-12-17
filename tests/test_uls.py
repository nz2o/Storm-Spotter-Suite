"""FCC ULS sync (FR-24), geocoding with cache and fixes (FR-25), job records (FR-26) and the
Amateur operators map layer (FR-10). Synthetic FCC files; the FCC and geocoders are mocked."""

import io
import zipfile
from datetime import timedelta

import httpx
import pytest
import respx
from django.contrib.gis.geos import Point
from django.test import override_settings
from django.utils import timezone

from apps.core.models import ZipCentroid
from apps.uls import config, fcc, geocode, jobs, load, normalize
from apps.uls.models import AddressOverride, Geocode, License, Precision, Run

pytestmark = pytest.mark.django_db

ULS = "https://data.fcc.gov/download/pub/uls"
CENSUS = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"


@pytest.fixture(autouse=True)
def no_request_spacing(monkeypatch):
    monkeypatch.setattr(fcc, "PAUSE", 0)


def hd(usi, call, status="A", service="HA", expires="05/09/2031"):
    f = [""] * 59
    f[0], f[1], f[4], f[5], f[6] = "HD", str(usi), call, status, service
    f[7], f[8], f[43] = "03/24/2021", expires, "12/14/2026"
    return "|".join(f)


def en(usi, call, last, street, city, state, zip_code, po="", kind="I", first="PAT"):
    f = [""] * 30
    f[0], f[1], f[4], f[5] = "EN", str(usi), call, "L"
    f[7], f[8], f[10] = f"{last}, {first}", first, last
    f[15], f[16], f[17], f[18], f[19], f[23] = street, city, state, zip_code, po, kind
    return "|".join(f)


def am(usi, call, cls="G", trustee=""):
    f = [""] * 18
    f[0], f[1], f[4], f[5], f[8] = "AM", str(usi), call, cls, trustee
    return "|".join(f)


def make_zip(hds, ens, ams):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("HD.dat", "\r\n".join(hds) + "\r\n")
        z.writestr("EN.dat", "\r\n".join(ens) + "\r\n")
        z.writestr("AM.dat", "\r\n".join(ams) + "\r\n")
        z.writestr("counts", "File Creation Date: test\n")
    return buf.getvalue()


def base_file(bravo_street="9 Elm Rd"):
    return make_zip(
        [
            hd(1, "K4AAA"),
            hd(2, "K4BBB"),
            hd(3, "W4CLB", service="HV"),
            hd(4, "N4EXP", status="E"),  # expired: not kept
            hd(5, "WQZ123", service="ZA"),  # not amateur
            hd(6, "KK4BOX"),
        ],
        [
            en(1, "K4AAA", "ALPHA", "123 North Main Street", "Nashville", "TN", "372011234"),
            en(2, "K4BBB", "BRAVO", bravo_street, "Memphis", "TN", "38103"),
            en(3, "W4CLB", "CLUB", "1 Radio Way", "Huntsville", "AL", "35801", kind="B"),
            en(4, "N4EXP", "OLD", "5 Gone St", "Nashville", "TN", "37201"),
            en(5, "WQZ123", "GMRS", "7 Other St", "Nashville", "TN", "37201"),
            en(6, "KK4BOX", "BOX", "", "Knoxville", "TN", "37902", po="44"),
        ],
        [am(1, "K4AAA", "E"), am(2, "K4BBB", "T"), am(3, "W4CLB", "", trustee="K4AAA"),
         am(6, "KK4BOX", "G")],
    )  # fmt: skip


def load_bytes(data, full=True):
    return load.load(fcc.open_zip(io.BytesIO(data), full=full), full=full)


@pytest.fixture
def zips():
    for code, lat, lon in [("37201", 36.16, -86.78), ("38103", 35.15, -90.05),
                           ("37902", 35.96, -83.92), ("35801", 34.73, -86.58)]:  # fmt: skip
        ZipCentroid.objects.create(zip_code=code, location=Point(lon, lat, srid=4326))


def on(**extra):
    return config.save(enabled=True, states=["TN", "AL"], geocoders="census", **extra)


# --- normalization ------------------------------------------------------------------------


def test_normalization_makes_spellings_agree():
    a = normalize.normalized("123 North Main Street, Apt. 4", "Nashville", "tn", "37201-1234")
    b = normalize.normalized("123 N Main St Apt 4", "NASHVILLE", "TN", "37201")
    assert a == b == "123 N MAIN ST APT 4, NASHVILLE, TN 37201"
    assert normalize.key(a) == normalize.key(b)
    assert normalize.street_line("P.O. Box 12") == "PO BOX 12"
    assert normalize.zip5("372") == ""


@pytest.mark.parametrize("street", [
    "PO Box 12", "P.O. Box 12", "P O Box 12", "P. O. Box 12", "p.o.box 12", "POBox 12",
    "Post Office Box 12", "POB 12", "Box 12", "PO Box #12", "P.O. Drawer 5 PO Box 9",
])  # fmt: skip
def test_po_boxes_however_written(street):
    assert normalize.is_po_box(street)


@pytest.mark.parametrize("street", [
    "123 Box Elder Rd", "12 Boxwood Dr", "RR 2 Box 10", "PMB 5, 100 Main St", "1 Post Rd",
])  # fmt: skip
def test_not_po_boxes(street):
    assert not normalize.is_po_box(street)


@respx.mock
def test_po_boxes_go_to_the_zip_centre_without_a_geocoder(zips):
    on()
    load_bytes(make_zip(
        [hd(1, "K4AAA"), hd(2, "K4BBB")],
        [en(1, "K4AAA", "A", "P. O. Box 77", "Nashville", "TN", "37201"),
         en(2, "K4BBB", "B", "123 Main St", "Nashville", "TN", "37201")],
        [],
    ))  # fmt: skip
    route = respx.post(CENSUS).mock(side_effect=census_reply)
    counts, _ = geocode.run()
    sent = route.calls[0].request.content.decode()
    assert "BOX" not in sent.upper() and "MAIN" in sent
    box = License.objects.get(callsign="K4AAA")
    assert box.precision == Precision.ZIP and box.geocode_source == "po_box"
    assert box.geocode_due is None and counts["po_box"] == 1
    from apps.uls import problems

    assert problems.count() == 0
    # Its ZIP has no centre: then it is a problem.
    ZipCentroid.objects.filter(zip_code="37201").delete()
    License.objects.filter(callsign="K4AAA").update(geocode_due=timezone.now())
    geocode.run()
    found, _ = problems.rows()
    assert [r["reason"] for r in found] == ["po_box"]


def test_raw_key_matches_the_loader_sql():
    load_bytes(base_file())
    lic = License.objects.get(callsign="K4AAA")
    assert lic.raw_key == normalize.raw_key(
        lic.street, lic.po_box, lic.city, lic.state, lic.zip_code
    )


def test_a_line_break_inside_a_field_is_rejoined():
    line = en(9, "K9ZZZ", "SPLIT", "12 Long", "Town", "TN", "37201")
    broken = line.replace("12 Long", "12\r\nLong")
    data = make_zip([hd(9, "K9ZZZ")], [broken], [am(9, "K9ZZZ")])
    load_bytes(data)
    assert License.objects.get(usi=9).street == "12 Long"


# --- loading ------------------------------------------------------------------------------


def test_full_load_keeps_active_amateur_licences_only():
    counts = load_bytes(base_file())
    assert counts["added"] == 4 and counts["active"] == 4
    assert set(License.objects.values_list("callsign", flat=True)) == {
        "K4AAA", "K4BBB", "W4CLB", "KK4BOX",
    }  # fmt: skip
    club = License.objects.get(callsign="W4CLB")
    assert club.applicant_type == "B" and club.trustee_callsign == "K4AAA"
    a = License.objects.get(callsign="K4AAA")
    assert a.operator_class == "E" and a.expires.year == 2031 and a.geocode_due is not None


def test_reload_rewrites_nothing_unchanged_and_requeues_moved_addresses():
    load_bytes(base_file())
    License.objects.filter(callsign="K4BBB").update(
        location=Point(-90, 35, srid=4326), precision="address", geocode_due=None
    )
    License.objects.filter(callsign="K4AAA").update(
        location=Point(-86, 36, srid=4326), precision="address", geocode_due=None
    )
    again = load_bytes(base_file())
    assert again["added"] == 0 and again["updated"] == 0 and again["removed"] == 0
    moved = base_file("10 Oak Rd")
    counts = load_bytes(moved)
    assert counts["updated"] == 1
    b = License.objects.get(callsign="K4BBB")
    assert b.location is None and b.precision == "" and b.geocode_due is not None
    a = License.objects.get(callsign="K4AAA")
    assert a.location is not None and a.geocode_due is None  # kept: same address


def test_full_load_removes_licences_gone_from_the_file_but_refuses_a_truncated_one():
    load_bytes(base_file())
    fewer = make_zip(
        [hd(1, "K4AAA"), hd(2, "K4BBB"), hd(3, "W4CLB", service="HV")],
        [en(1, "K4AAA", "ALPHA", "123 North Main Street", "Nashville", "TN", "37201"),
         en(2, "K4BBB", "BRAVO", "9 Elm Rd", "Memphis", "TN", "38103"),
         en(3, "W4CLB", "CLUB", "1 Radio Way", "Huntsville", "AL", "35801", kind="B")],
        [],
    )  # fmt: skip
    assert load_bytes(fewer)["removed"] == 1
    tiny = make_zip([hd(1, "K4AAA")], [en(1, "K4AAA", "A", "1 St", "X", "TN", "37201")], [])
    with pytest.raises(load.LoadError):
        load_bytes(tiny)
    assert License.objects.count() == 3


def test_daily_file_adds_changes_and_cancels():
    load_bytes(base_file())
    daily = make_zip(
        [hd(2, "K4BBB", status="C"), hd(7, "AC4NEW"), hd(1, "K4AAA", expires="05/09/2035")],
        [en(7, "AC4NEW", "NEW", "2 Pine Ln", "Nashville", "TN", "37201"),
         en(1, "K4AAA", "ALPHA", "123 North Main Street", "Nashville", "TN", "372011234")],
        [am(7, "AC4NEW", "T"), am(1, "K4AAA", "E")],
    )  # fmt: skip
    counts = load_bytes(daily, full=False)
    assert counts["added"] == 1 and counts["updated"] == 1 and counts["removed"] == 1
    assert not License.objects.filter(callsign="K4BBB").exists()
    assert License.objects.get(callsign="K4AAA").expires.year == 2035


def test_a_daily_file_with_no_changes_is_fine():
    load_bytes(base_file())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("counts", "File Creation Date: Mon Dec 14 08:00:09 EST 2026\n")
    counts = load_bytes(buf.getvalue(), full=False)
    assert counts["records"] == 0 and counts["removed"] == 0 and counts["active"] == 4
    with pytest.raises(fcc.FccError):
        load_bytes(buf.getvalue(), full=True)


# --- geocoding ------------------------------------------------------------------------------


def census_reply(request):
    rows = request.content.decode("latin-1")
    out = []
    for line in rows.splitlines():
        if not line.startswith(("0", "1", "2", "3", "4", "5", "6", "7", "8", "9")):
            continue
        ident = line.split(",")[0].strip('"')
        if "MAIN" in line or "RADIO" in line:
            out.append(f'"{ident}","x","Match","Exact","MATCHED","-86.7,36.1","1","L"')
        else:
            out.append(f'"{ident}","x","No_Match"')
    return httpx.Response(200, text="\n".join(out))


@respx.mock
def test_geocoding_uses_census_then_zip_centres_and_caches(zips):
    on()
    load_bytes(base_file())
    route = respx.post(CENSUS).mock(side_effect=census_reply)
    counts, errors = geocode.run()
    assert not errors and route.call_count == 1
    a = License.objects.get(callsign="K4AAA")
    assert a.precision == Precision.ADDRESS and a.geocode_source == "census"
    assert a.geocode_due is None
    b = License.objects.get(callsign="K4BBB")
    assert b.precision == Precision.ZIP and b.geocode_due is not None  # retry later
    box = License.objects.get(callsign="KK4BOX")
    assert box.precision == Precision.ZIP and box.geocode_source == "po_box"
    assert counts["census_found"] == 2 and counts["po_box"] == 1
    assert Geocode.objects.filter(location__isnull=False).count() == 2
    # The same address spelled differently, from another licence: from the cache.
    daily = make_zip([hd(8, "K4CCC")],
                     [en(8, "K4CCC", "C", "123 N Main St", "NASHVILLE", "TN", "37201")],
                     [am(8, "K4CCC", "G")])  # fmt: skip
    load_bytes(daily, full=False)
    counts, _ = geocode.run()
    assert route.call_count == 1 and counts["cache"] == 1
    assert License.objects.get(callsign="K4CCC").precision == Precision.ADDRESS


@respx.mock
def test_only_chosen_states_are_geocoded(zips):
    config.save(enabled=True, states=["AL"], geocoders="census")
    load_bytes(base_file())
    respx.post(CENSUS).mock(side_effect=census_reply)
    geocode.run()
    assert License.objects.get(callsign="W4CLB").precision == Precision.ADDRESS
    assert License.objects.get(callsign="K4AAA").precision == ""


@respx.mock
def test_census_down_leaves_addresses_waiting(zips):
    on()
    load_bytes(base_file())
    respx.post(CENSUS).respond(503)
    counts, errors = geocode.run()
    assert counts["errors"] == 1 and errors
    assert not Geocode.objects.exists()  # a failure isn't cached as "not found"
    assert License.objects.get(callsign="K4AAA").geocode_due is not None


def test_nominatim_gets_census_misses(zips, monkeypatch):
    from apps.reports import geocode as single

    config.save(enabled=True, states=["TN"], geocoders="census,nominatim")
    load_bytes(base_file())
    monkeypatch.setattr(single, "nominatim", lambda q: (35.1, -90.0) if "ELM" in q else None)
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        counts, _ = geocode.run()
    assert counts["nominatim_found"] == 1
    assert License.objects.get(callsign="K4BBB").geocode_source == "nominatim"


@respx.mock
def test_overrides_pin_hide_zip_and_correct(zips, admin_user):
    on()
    load_bytes(base_file())
    respx.post(CENSUS).mock(side_effect=census_reply)
    geocode.run()
    b = License.objects.get(callsign="K4BBB")
    AddressOverride.objects.create(
        raw_key=b.raw_key, address="9 Elm Rd", action="pin", location=Point(-90.1, 35.2)
    )
    geocode.relocate(b.raw_key)
    b.refresh_from_db()
    assert b.precision == Precision.PINNED and b.location.x == pytest.approx(-90.1)
    AddressOverride.objects.filter(raw_key=b.raw_key).update(action="hide", location=None)
    geocode.relocate(b.raw_key)
    b.refresh_from_db()
    assert b.precision == Precision.HIDDEN and b.location is None
    # A fix survives the weekly reload while the filed address stays the same.
    load_bytes(base_file())
    geocode.run()
    b.refresh_from_db()
    assert b.precision == Precision.HIDDEN
    # Corrected: looked up once (single lookup), then from the cache.
    respx.get(
        url__startswith="https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
    ).respond(json={"result": {"addressMatches": [{"coordinates": {"x": -90.04, "y": 35.14}}]}})
    assert geocode.lookup_one("9 Elm Road, Memphis, TN 38103")[2] == "census"
    AddressOverride.objects.filter(raw_key=b.raw_key).update(
        action="correct", corrected="9 Elm Road, Memphis, TN 38103"
    )
    geocode.relocate(b.raw_key)
    b.refresh_from_db()
    assert b.precision == Precision.ADDRESS and b.geocode_source == "cache"


# --- jobs ----------------------------------------------------------------------------------


def test_tick_does_nothing_while_off():
    with respx.mock(assert_all_mocked=True):
        jobs.tick()
    assert not Run.objects.exists()


@respx.mock
def test_tick_loads_the_full_file_then_only_newer_daily_files(zips):
    on()
    when = "Mon, 14 Dec 2026 13:00:00 GMT"
    respx.head(f"{ULS}/complete/l_amat.zip").respond(headers={"last-modified": when})
    respx.get(f"{ULS}/complete/l_amat.zip").respond(
        content=base_file(), headers={"last-modified": when}
    )
    respx.post(CENSUS).mock(side_effect=census_reply)
    for day in fcc.DAYS:  # nothing newer than the full file yet
        respx.head(f"{ULS}/daily/l_am_{day}.zip").respond(headers={"last-modified": when})
    jobs.tick()
    runs = list(Run.objects.order_by("started_at"))
    assert [r.kind for r in runs] == ["full", "geocode"]
    assert runs[0].status == "ok" and runs[0].counts["added"] == 4
    assert License.objects.get(callsign="K4AAA").precision == Precision.ADDRESS
    # The next day: the full file isn't due; one daily file is newer than it, the rest older.
    yesterday()
    daily = make_zip([hd(2, "K4BBB", status="C")], [], [])
    respx.routes.clear()
    respx.post(CENSUS).mock(side_effect=census_reply)
    for day in fcc.DAYS:
        stamp = "Tue, 15 Dec 2026 13:00:00 GMT" if day == "tue" else "Sun, 13 Dec 2026 13:00:00 GMT"
        respx.head(f"{ULS}/daily/l_am_{day}.zip").respond(headers={"last-modified": stamp})
    got = respx.get(f"{ULS}/daily/l_am_tue.zip").respond(content=daily)
    jobs.tick()
    assert got.call_count == 1
    assert not License.objects.filter(callsign="K4BBB").exists()
    assert Run.objects.filter(kind="daily", status="ok").count() == 1
    yesterday()
    jobs.tick()  # nothing new: no new runs
    assert got.call_count == 1 and Run.objects.count() == 3


def yesterday(service="amateur"):
    """As if the last FCC check was a day ago (the job asks once a day)."""
    config.set_service_state(
        service, checked_at=(timezone.now() - timedelta(days=1, hours=1)).isoformat()
    )


@respx.mock
def test_the_fcc_is_asked_once_a_day(zips):
    on()
    when = "Sun, 13 Dec 2026 14:10:00 GMT"
    head = respx.head(url__regex=rf"{ULS}/.*").respond(headers={"last-modified": when})
    respx.get(f"{ULS}/complete/l_amat.zip").respond(
        content=base_file(), headers={"last-modified": when}
    )
    respx.post(CENSUS).mock(side_effect=census_reply)
    jobs.tick()
    asked = head.call_count
    assert asked == 8  # the full file, then the seven daily files
    jobs.tick()  # an hour later: the FCC isn't asked again today
    assert head.call_count == asked
    yesterday()
    jobs.tick()  # a new day: asked again (full file not due: just the daily files)
    assert head.call_count == asked + 7
    jobs.run_now("daily")  # "Run now" always asks
    assert head.call_count == asked + 14


@respx.mock
def test_a_rate_limit_stops_asking_until_the_cooldown_ends():
    from apps.core import upstream

    on()
    head = respx.head(f"{ULS}/complete/l_amat.zip").respond(429, headers={"retry-after": "600"})
    jobs.tick()
    assert head.call_count == 1 and upstream.cooldown_remaining("data.fcc.gov") > 500
    assert not Run.objects.filter(kind="full").exists()
    jobs.tick()  # cooling down: nothing asked
    assert head.call_count == 1
    with pytest.raises(fcc.FccError):
        jobs.run_now("full")
    assert head.call_count == 1


def test_last_publish_is_the_most_recent_check_hour():
    from datetime import UTC, datetime

    morning = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
    evening = datetime(2026, 12, 17, 20, 0, tzinfo=UTC)
    assert jobs.last_publish(morning) == datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    assert jobs.last_publish(evening) == datetime(2026, 12, 17, 16, 0, tzinfo=UTC)


@respx.mock
def test_a_full_load_is_brought_up_to_date_with_newer_daily_files_at_once(zips):
    on()
    when = "Sun, 13 Dec 2026 14:10:00 GMT"
    respx.head(f"{ULS}/complete/l_amat.zip").respond(headers={"last-modified": when})
    respx.get(f"{ULS}/complete/l_amat.zip").respond(
        content=base_file(), headers={"last-modified": when}
    )
    for day in fcc.DAYS:
        stamp = "Tue, 15 Dec 2026 13:00:00 GMT" if day == "tue" else when
        respx.head(f"{ULS}/daily/l_am_{day}.zip").respond(headers={"last-modified": stamp})
    respx.get(f"{ULS}/daily/l_am_tue.zip").respond(
        content=make_zip([hd(2, "K4BBB", status="C")], [], [])
    )
    respx.post(CENSUS).mock(side_effect=census_reply)
    jobs.run_now("full")
    assert [r.kind for r in Run.objects.order_by("started_at")] == ["full", "daily"]
    assert not License.objects.filter(callsign="K4BBB").exists()


@respx.mock
def test_a_failed_download_is_recorded():
    on()
    respx.head(f"{ULS}/complete/l_amat.zip").respond(headers={})
    respx.get(f"{ULS}/complete/l_amat.zip").respond(500)
    jobs.tick()
    run = Run.objects.get()
    assert run.kind == "full" and run.status == "failed" and "l_amat.zip" in run.error


def test_only_one_job_at_a_time():
    with jobs._Lock(), pytest.raises(jobs.Busy):
        jobs.run_now("geocode")


# --- map layer -----------------------------------------------------------------------------


@pytest.fixture
def placed():
    on()
    load_bytes(base_file())
    License.objects.filter(callsign__in=["K4AAA", "W4CLB"]).update(
        location=Point(-86.78, 36.16, srid=4326), precision="address"
    )
    License.objects.filter(callsign="KK4BOX").update(
        location=Point(-86.7, 36.1, srid=4326), precision="zip"
    )


BOX = "?bbox=-87.5,35.5,-86,36.5"


def test_layer_for_signed_in_users_by_default(client, django_user_model, placed):
    assert client.get("/map/operators/" + BOX).status_code == 404
    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)
    data = client.get("/map/operators/" + BOX).json()
    assert len(data["groups"]) == 1  # one spot, two licences; the ZIP one hidden
    assert {o["call"] for o in data["groups"][0]["ops"]} == {"K4AAA", "W4CLB"}
    assert data["groups"][0]["fix"] == ""
    assert client.get("/map/operators/?bbox=-95,30,-80,40").json()["zoomIn"] is True


def test_layer_options(client, placed, admin_user):
    config.save(audience="everyone", show_approximate=True)
    data = client.get("/map/operators/" + BOX).json()
    assert sum(len(g["ops"]) for g in data["groups"]) == 3
    assert any(g["approx"] for g in data["groups"])
    client.force_login(admin_user)
    with override_settings(ADMIN_BASE_URL="https://admin.example"):
        fix = client.get("/map/operators/" + BOX).json()["groups"][0]["fix"]
    assert fix.startswith("https://admin.example/config/uls/address/")
    config.save(enabled=False)
    assert client.get("/map/operators/" + BOX).status_code == 404


def test_map_config_only_when_visible(django_user_model):
    from apps.uls.views import map_config

    assert map_config(None) == {}
    on()
    user = django_user_model.objects.create_user("viewer", password="x")
    assert map_config(user)["ulsUrl"] == "/map/operators/"


# --- Config pages --------------------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_config_page_and_settings(admin_client):
    page = admin_client.get("/config/uls/").content.decode()
    assert "Keep FCC licences" in page and "GMRS" in page
    admin_client.post("/config/uls/save/", {
        "enabled": "on", "amateur": "on", "states": ["TN", "XX"], "geocoders": "census",
        "daily": "on", "full_every": "14", "retry_days": "0", "audience": "everyone",
    })  # fmt: skip
    cfg = config.get()
    assert cfg["enabled"] and cfg["states"] == ["TN"] and cfg["full_every"] == 14
    assert cfg["retry_days"] == 0 and cfg["audience"] == "everyone"


@pytest.mark.urls("spotter.urls_admin")
def test_problems_list_and_fixing_an_address(admin_client, zips):
    on()
    load_bytes(base_file())
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()
    page = admin_client.get("/config/uls/problems/").content.decode()
    assert "9 Elm Rd" in page and "KK4BOX" not in page  # a PO box at its ZIP centre is fine
    b = License.objects.get(callsign="K4BBB")
    assert "K4BBB" in admin_client.get(f"/config/uls/address/{b.raw_key}/").content.decode()
    admin_client.post(
        f"/config/uls/address/{b.raw_key}/", {"action": "pin", "lat": "35.2", "lon": "-90.1"}
    )
    b.refresh_from_db()
    assert b.precision == Precision.PINNED
    from apps.uls import problems

    assert "9 Elm Rd" not in [r["street"] for r in problems.rows()[0]]
    assert "Pinned on the map" in admin_client.get("/config/uls/problems/").content.decode()
    csv_text = admin_client.get("/config/uls/problems/?format=csv").content.decode()
    assert csv_text.startswith("Address as filed") and "KK4BOX" not in csv_text
    admin_client.post(f"/config/uls/address/{b.raw_key}/", {"action": "remove"})
    assert not AddressOverride.objects.exists()
    found = admin_client.get("/config/uls/callsign/?call=k4bbb")
    assert found.url.endswith(f"/config/uls/address/{b.raw_key}/")


@pytest.mark.urls("spotter.urls_admin")
def test_run_now_queues_the_job(admin_client, monkeypatch):
    from apps.uls import tasks

    sent = []
    monkeypatch.setattr(tasks.run_now, "delay", lambda kind, uid: sent.append(kind))
    admin_client.post("/config/uls/run/", {"kind": "geocode"})
    assert sent == ["geocode"]
    assert admin_client.post("/config/uls/run/", {"kind": "bogus"}).status_code == 404


@pytest.mark.urls("spotter.urls_admin")
def test_one_fix_covers_every_spelling_of_an_address(admin_client, zips):
    on()
    load_bytes(make_zip(
        [hd(1, "K4AAA"), hd(2, "K4BBB")],
        [en(1, "K4AAA", "A", "6902 Hamilton Lane", "Delmar", "TN", "37201"),
         en(2, "K4BBB", "B", "6902 Hamilton Ln", "DELMAR", "TN", "37201")],
        [],
    ))  # fmt: skip
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()
    from apps.uls import problems

    found, total = problems.rows()
    assert total == 1 and found[0]["n"] == 2 and found[0]["spellings"] == 2
    admin_client.post(
        f"/config/uls/address/{found[0]['raw_key']}/", {"action": "pin", "lat": "36", "lon": "-86"}
    )
    assert AddressOverride.objects.count() == 2
    assert set(License.objects.values_list("precision", flat=True)) == {Precision.PINNED}
    assert problems.count() == 0


def test_problem_count_for_the_menu(zips):
    from apps.uls import problems

    assert problems.count_cached() == 0
    on()
    load_bytes(base_file())
    License.objects.filter(callsign="K4BBB").update(precision="zip")
    problems.forget_count()
    assert problems.count_cached() == 1


def test_retry_after_a_miss(zips):
    on(retry_days=30)
    load_bytes(base_file())
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()
    miss = Geocode.objects.get(location__isnull=True)
    assert (miss.retry_after - timezone.now()) > timedelta(days=29)


# --- GMRS (owner request 2026-12-17) -------------------------------------------------------


def gmrs_file(*extra):
    return make_zip(
        [hd(101, "WRAB123", service="ZA"), hd(102, "WRCD456", service="ZA"),
         hd(103, "WRZZ999", service="ZA", status="E"), *extra],
        [en(101, "WRAB123", "GAMMA", "123 North Main Street", "Nashville", "TN", "37201"),
         en(102, "WRCD456", "DELTA", "4 Oak St", "Memphis", "TN", "38103"),
         en(103, "WRZZ999", "OLD", "5 Gone St", "Nashville", "TN", "37201")],
        [],
    )  # fmt: skip


def test_gmrs_and_amateur_loads_leave_each_other_alone():
    load_bytes(base_file())
    counts = load.load(fcc.open_zip(io.BytesIO(gmrs_file())), full=True, service="gmrs")
    assert counts["added"] == 2 and counts["removed"] == 0 and counts["active"] == 2
    # An amateur file never lists GMRS licences: they stay.
    assert load_bytes(base_file())["removed"] == 0
    assert License.objects.filter(service="gmrs").count() == 2
    assert License.objects.filter(service="amateur").count() == 4
    # The amateur file's GMRS-coded record (WQZ123) is still left out of amateur.
    assert not License.objects.filter(callsign="WQZ123").exists()
    daily = make_zip([hd(102, "WRCD456", service="ZA", status="C")], [], [])
    load.load(fcc.open_zip(io.BytesIO(daily), full=False), full=False, service="gmrs")
    assert set(License.objects.filter(service="gmrs").values_list("callsign", flat=True)) == {
        "WRAB123"
    }


@respx.mock
def test_tick_loads_gmrs_when_chosen_and_removes_it_when_not(zips):
    on(gmrs=True)
    when = "Sun, 13 Dec 2026 15:00:00 GMT"
    for name, body in (("l_amat.zip", base_file()), ("l_gmrs.zip", gmrs_file())):
        respx.head(f"{ULS}/complete/{name}").respond(headers={"last-modified": when})
        respx.get(f"{ULS}/complete/{name}").respond(content=body, headers={"last-modified": when})
    for prefix in ("l_am", "l_gm"):
        for day in fcc.DAYS:
            respx.head(f"{ULS}/daily/{prefix}_{day}.zip").respond(headers={"last-modified": when})
    respx.post(CENSUS).mock(side_effect=census_reply)
    jobs.tick()
    assert sorted(Run.objects.filter(kind="full").values_list("service", flat=True)) == [
        "amateur", "gmrs",
    ]  # fmt: skip
    gamma = License.objects.get(callsign="WRAB123")
    assert gamma.service == "gmrs" and gamma.precision == Precision.ADDRESS
    # Same address as K4AAA: one geocode serves both.
    assert gamma.location == License.objects.get(callsign="K4AAA").location
    config.save(gmrs=False)
    jobs.tick()  # removing a service needs no FCC request, so no waiting for tomorrow
    assert not License.objects.filter(service="gmrs").exists()
    assert License.objects.filter(service="amateur").count() == 4


def test_layer_marks_gmrs_and_offers_filters(client, django_user_model, placed):
    config.save(gmrs=True)
    load.load(fcc.open_zip(io.BytesIO(gmrs_file())), full=True, service="gmrs")
    License.objects.filter(callsign="WRAB123").update(
        location=Point(-86.78, 36.16, srid=4326), precision="address"
    )
    from apps.uls.views import map_config

    user = django_user_model.objects.create_user("viewer", password="x")
    cfg = map_config(user)
    assert cfg["ulsServices"] == [["amateur", "Amateur"], ["gmrs", "GMRS"]]
    assert "GMRS" in cfg["ulsLabel"]
    client.force_login(user)
    ops = client.get("/map/operators/" + BOX).json()["groups"][0]["ops"]
    gmrs = next(o for o in ops if o["call"] == "WRAB123")
    assert gmrs["service"] == "gmrs" and gmrs["class"] == "GMRS"
    config.save(gmrs=False)  # not kept any more: hidden at once, removed at the next run
    ops = client.get("/map/operators/" + BOX).json()["groups"][0]["ops"]
    assert all(o["service"] == "amateur" for o in ops)


@pytest.mark.urls("spotter.urls_admin")
def test_config_needs_a_service(admin_client):
    admin_client.post("/config/uls/save/", {"enabled": "on", "states": ["TN"]})
    assert not config.get()["enabled"]
    admin_client.post("/config/uls/save/", {"enabled": "on", "gmrs": "on", "states": ["TN"]})
    cfg = config.get()
    assert cfg["enabled"] and cfg["gmrs"] and not cfg["amateur"]
    assert config.services(cfg) == ["gmrs"]
