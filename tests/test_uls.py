"""FCC ULS sync (FR-24), geocoding with cache and fixes (FR-25), job records (FR-26) and the
Amateur operators map layer (FR-10). Synthetic FCC files; the FCC and geocoders are mocked."""

import io
import zipfile
from datetime import UTC, timedelta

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


def test_full_load_keeps_active_amateur_licenses_only():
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


def test_full_load_removes_licenses_gone_from_the_file_but_refuses_a_truncated_one():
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
    # The same address spelled differently, from another license: from the cache.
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
    assert b.precision == Precision.ADDRESS and b.geocode_source == "override"


# --- jobs ----------------------------------------------------------------------------------


def test_tick_does_nothing_while_off():
    with respx.mock(assert_all_mocked=True):
        jobs.tick()
    assert not Run.objects.exists()


def http_date(dt):
    from email.utils import format_datetime

    return format_datetime(dt.astimezone(UTC), usegmt=True)


def posted_on(day):
    """The daily file the FCC posts on this date (it covers the day before)."""
    return fcc.DAYS[(day - timedelta(days=1)).weekday()]


def mock_full(name="l_amat.zip", body=None, when=None):
    when = http_date(when or timezone.now())
    head = respx.head(f"{ULS}/complete/{name}").respond(headers={"last-modified": when})
    get = respx.get(f"{ULS}/complete/{name}").respond(
        content=body if body is not None else base_file(), headers={"last-modified": when}
    )
    return head, get


def yesterday(service="amateur"):
    """As if the last FCC check was a day ago (the job asks once a day)."""
    config.set_service_state(
        service, checked_at=(timezone.now() - timedelta(days=1, hours=1)).isoformat()
    )


@respx.mock
def test_tick_loads_the_full_file_then_only_newer_daily_files(zips):
    on()
    now = timezone.now()
    head, get = mock_full()
    daily_any = respx.get(url__regex=rf"{ULS}/daily/.*").respond(500)
    respx.post(CENSUS).mock(side_effect=census_reply)
    jobs.tick()
    runs = list(Run.objects.order_by("started_at"))
    assert [r.kind for r in runs] == ["full", "geocode"]
    assert runs[0].status == "ok" and runs[0].counts["added"] == 4
    assert License.objects.get(callsign="K4AAA").precision == Precision.ADDRESS
    assert daily_any.call_count == 0  # nothing posted since the full file
    # As if the full file were two days old: the two daily files posted since are fetched
    # by name, no checks first; the newer one is applied, one not posted yet is dropped.
    config.set_service_state(
        "amateur", full_modified=(now - timedelta(days=2)).isoformat(), daily_modified=None
    )
    yesterday()
    respx.routes.clear()
    respx.post(CENSUS).mock(side_effect=census_reply)
    first = posted_on((now - timedelta(days=1)).astimezone(UTC).date())
    second = posted_on(now.astimezone(UTC).date())
    new = respx.get(f"{ULS}/daily/l_am_{first}.zip").respond(
        content=make_zip([hd(2, "K4BBB", status="C")], [], []),
        headers={"last-modified": http_date(now - timedelta(days=1))},
    )
    old = respx.get(f"{ULS}/daily/l_am_{second}.zip").respond(
        content=make_zip([hd(1, "K4AAA", status="C")], [], []),
        headers={"last-modified": http_date(now - timedelta(days=8))},
    )
    jobs.tick()
    assert new.call_count == 1 and old.call_count == 1
    assert not License.objects.filter(callsign="K4BBB").exists()
    assert License.objects.filter(callsign="K4AAA").exists()  # the stale file wasn't read
    assert Run.objects.filter(kind="daily", status="ok").count() == 1
    count = Run.objects.count()
    yesterday()
    jobs.tick()  # the next check: just today's file, still not posted: no new runs
    assert old.call_count == 2 and new.call_count == 1 and Run.objects.count() == count


@respx.mock
def test_the_fcc_is_asked_once_a_day(zips):
    on()
    now = timezone.now()
    head, get = mock_full()
    respx.post(CENSUS).mock(side_effect=census_reply)
    jobs.tick()
    assert (head.call_count, get.call_count) == (1, 1)
    jobs.tick()  # an hour later: the FCC isn't asked again today
    assert (head.call_count, get.call_count) == (1, 1)
    # The next day: one request, for the one new daily file (the full file isn't due).
    a_day_ago = (now - timedelta(days=1)).isoformat()
    config.set_service_state("amateur", full_modified=a_day_ago, daily_modified=a_day_ago)
    yesterday()
    daily = respx.get(url__regex=rf"{ULS}/daily/l_am_.*").respond(
        content=make_zip([], [], []), headers={"last-modified": http_date(now)}
    )
    jobs.tick()
    assert daily.call_count == 1 and head.call_count == 1
    jobs.run_now("daily")  # "Run now" always asks
    assert daily.call_count <= 2


@respx.mock
def test_far_behind_loads_the_full_file_instead_of_daily_files(zips):
    on()
    now = timezone.now()
    head, get = mock_full()
    respx.post(CENSUS).mock(side_effect=census_reply)
    jobs.tick()
    config.set_service_state("amateur", daily_modified=(now - timedelta(days=10)).isoformat())
    daily = respx.get(url__regex=rf"{ULS}/daily/.*").respond(500)
    jobs.run_now("daily")
    assert get.call_count == 2 and daily.call_count == 0
    assert jobs.daily_files(now - timedelta(days=3), now) is not None
    assert jobs.daily_files(now - timedelta(days=10), now) is None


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
    now = timezone.now()
    mock_full(when=now - timedelta(days=1))
    name = posted_on(now.astimezone(UTC).date())
    respx.get(f"{ULS}/daily/l_am_{name}.zip").respond(
        content=make_zip([hd(2, "K4BBB", status="C")], [], []),
        headers={"last-modified": http_date(now)},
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
    assert len(data["groups"]) == 1  # one spot, two licenses; the ZIP one hidden
    assert {o["call"] for o in data["groups"][0]["ops"]} == {"K4AAA", "W4CLB"}
    assert data["groups"][0]["fix"] == ""
    assert "clusters" in client.get("/map/operators/?bbox=-95,30,-80,40").json()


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
    assert "Keep FCC licenses" in page and "GMRS" in page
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
    # An amateur file never lists GMRS licenses: they stay.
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
    mock_full()
    mock_full("l_gmrs.zip", gmrs_file())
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


# --- ignoring addresses (owner request 2026-12-17) -----------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_ignoring_addresses_takes_them_off_the_list_only(admin_client, zips):
    from apps.uls import problems

    on()
    load_bytes(make_zip(
        [hd(1, "K4AAA"), hd(2, "K4BBB"), hd(3, "K4CCC"), hd(4, "K4DDD")],
        [en(1, "K4AAA", "A", "1 Nowhere Rd", "Nashville", "TN", "37201"),
         en(2, "K4BBB", "B", "2 Nowhere Rd", "Nashville", "TN", "37201"),
         en(3, "K4CCC", "C", "3 Nowhere Road", "Nashville", "TN", "37201"),
         en(4, "K4DDD", "D", "3 Nowhere Rd", "NASHVILLE", "TN", "37201")],
        [],
    ))  # fmt: skip
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()
    found, total = problems.rows()
    assert total == 3
    a, c = License.objects.get(callsign="K4AAA"), License.objects.get(callsign="K4CCC")
    before = (a.precision, a.location)
    # Tick two (one of them spelled two ways) and ignore them.
    admin_client.post("/config/uls/problems/bulk/", {
        "do": "ignore", "keys": [str(a.raw_key), str(c.raw_key)],
        "next": "/config/uls/problems/?state=TN",
    })  # fmt: skip
    assert problems.count() == 1 and problems.count(ignored=True) == 2
    assert AddressOverride.objects.filter(action="ignore").count() == 3  # every spelling
    a.refresh_from_db()
    assert (a.precision, a.location) == before  # nothing else changes
    page = admin_client.get("/config/uls/problems/").content.decode()
    assert "1 Nowhere Rd" not in page and "Show ignored (2)" in page
    assert "1 Nowhere Rd" in admin_client.get("/config/uls/problems/?ignored=1").content.decode()
    # Geocoding carries on as usual for an ignored address.
    License.objects.filter(raw_key=a.raw_key).update(geocode_due=timezone.now())
    Geocode.objects.all().delete()  # (so it has to be looked up again)
    with respx.mock:
        route = respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()
    assert "1 NOWHERE RD" in route.calls[0].request.content.decode()
    a.refresh_from_db()
    assert a.geocode_source != "override" and a.precision == Precision.ZIP
    # Back on the list.
    admin_client.post("/config/uls/problems/bulk/", {"do": "unignore", "keys": [str(a.raw_key)]})
    assert problems.count() == 2


@pytest.mark.urls("spotter.urls_admin")
def test_ignore_from_the_fix_page_and_real_fixes_are_kept(admin_client, zips):
    from apps.uls import problems

    on()
    load_bytes(base_file())
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()
    b = License.objects.get(callsign="K4BBB")
    admin_client.post(f"/config/uls/address/{b.raw_key}/", {"action": "ignore"})
    assert problems.count() == 0
    assert AddressOverride.objects.get(raw_key=b.raw_key).action == "ignore"
    # Ignored ones aren't listed with the real fixes.
    assert problems.overrides() == []
    # A real fix isn't replaced by a bulk ignore.
    AddressOverride.objects.filter(raw_key=b.raw_key).update(action="hide")
    admin_client.post("/config/uls/problems/bulk/", {"do": "ignore", "keys": [str(b.raw_key)]})
    assert AddressOverride.objects.get(raw_key=b.raw_key).action == "hide"


# --- sorting and pinning several at once (owner request 2026-12-17) -------------------------


def three_problems():
    on()
    load_bytes(make_zip(
        [hd(1, "W4ZZZ"), hd(2, "K4AAA"), hd(3, "N4MMM"), hd(4, "KB4QQQ")],
        [en(1, "W4ZZZ", "A", "1 Nowhere Rd", "Athens", "TN", "37303"),
         en(2, "K4AAA", "B", "2 Nowhere Rd", "Memphis", "TN", "38103"),
         en(3, "N4MMM", "C", "3 Nowhere Rd", "Bristol", "TN", "37620"),
         en(4, "KB4QQQ", "D", "3 Nowhere Rd", "Bristol", "TN", "37620")],
        [],
    ))  # fmt: skip
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()


def test_problems_can_be_sorted(zips):
    from apps.uls import problems

    three_problems()

    def order(sort):
        return [r["city"] for r in problems.rows(sort=sort)[0]]

    assert order("city") == ["Athens", "Bristol", "Memphis"]
    assert order("-city") == ["Memphis", "Bristol", "Athens"]
    assert order("zip") == ["Athens", "Bristol", "Memphis"]
    assert order("-licenses")[0] == "Bristol"  # two licenses there
    assert order("callsign") == ["Memphis", "Bristol", "Athens"]  # K4AAA, KB4QQQ, W4ZZZ
    assert order("bogus") == order("address")


@pytest.mark.urls("spotter.urls_admin")
def test_sort_links_on_the_page(admin_client, zips):
    three_problems()
    page = admin_client.get("/config/uls/problems/?sort=-licenses").content.decode()
    assert page.index("3 Nowhere Rd") < page.index("1 Nowhere Rd")
    assert "sort=licenses" in page  # the active column's link flips the direction


@pytest.mark.urls("spotter.urls_admin")
def test_pin_several_addresses_to_one_place(admin_client, zips):
    from apps.uls import problems

    three_problems()
    a, b = License.objects.get(callsign="W4ZZZ"), License.objects.get(callsign="K4AAA")
    keys = [str(a.raw_key), str(b.raw_key)]
    page = admin_client.post("/config/uls/problems/bulk/", {"do": "pin", "keys": keys})
    text = page.content.decode()
    assert page.status_code == 200 and "Pin 2 addresses here" in text and "1 Nowhere Rd" in text
    # No pin placed yet: asked again, nothing saved.
    again = admin_client.post("/config/uls/problems/pin/", {"keys": keys})
    assert again.status_code == 200 and not AddressOverride.objects.exists()
    admin_client.post("/config/uls/problems/pin/", {
        "keys": keys, "lat": "36.10", "lon": "-86.70", "note": "post office",
        "next": "/config/uls/problems/?sort=city",
    })  # fmt: skip
    assert AddressOverride.objects.filter(action="pin", note="post office").count() == 2
    for lic in (a, b):
        lic.refresh_from_db()
        assert lic.precision == Precision.PINNED and lic.location.y == pytest.approx(36.10)
    assert problems.count() == 1
    assert (
        admin_client.post("/config/uls/problems/bulk/", {"do": "pin", "keys": []}).status_code
        == 302
    )  # nothing ticked


# --- zoom setting and count bubbles (owner request 2026-12-17) -----------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_zoom_setting(admin_client):
    admin_client.post("/config/uls/save/", {
        "enabled": "on", "amateur": "on", "states": ["TN"], "geocoders": "census",
        "full_every": "7", "retry_days": "90", "audience": "registered", "min_zoom": "0",
    })  # fmt: skip
    assert config.get()["min_zoom"] == 0
    admin_client.post("/config/uls/save/", {"enabled": "on", "amateur": "on", "min_zoom": "99"})
    assert config.get()["min_zoom"] == 0  # not a choice: unchanged


def test_map_gets_the_zoom_setting(django_user_model):
    from apps.uls.views import map_config

    on(min_zoom=7)
    user = django_user_model.objects.create_user("viewer", password="x")
    assert map_config(user)["ulsMinZoom"] == 7


def test_wide_views_come_as_count_bubbles(client, django_user_model, placed, monkeypatch):
    from apps.uls import views

    config.save(min_zoom=0, gmrs=True)
    load.load(fcc.open_zip(io.BytesIO(gmrs_file())), full=True, service="gmrs")
    License.objects.filter(callsign="WRAB123").update(
        location=Point(-86.78, 36.16, srid=4326), precision="address"
    )
    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)
    wide = client.get("/map/operators/?bbox=-100,25,-70,45").json()
    assert wide["groups"] == [] and wide["total"] == 3
    assert sum(c["n"] for c in wide["clusters"]) == 3
    only_gmrs = client.get("/map/operators/?bbox=-100,25,-70,45&svc=gmrs").json()
    assert only_gmrs["total"] == 1 and only_gmrs["clusters"][0]["gmrs"] is True
    # A small view that's still too busy for single markers: bubbles too.
    monkeypatch.setattr(views, "MAX_ROWS", 1)
    busy = client.get("/map/operators/" + BOX).json()
    assert "clusters" in busy and busy["total"] == 3
    monkeypatch.setattr(views, "MAX_ROWS", 3000)
    assert "clusters" not in client.get("/map/operators/" + BOX).json()


def test_google_maps_links(client, django_user_model, placed):
    from apps.uls import problems
    from apps.uls.models import maps_url

    assert maps_url("9 Elm Rd, Memphis, TN 38103") == (
        "https://www.google.com/maps/search/?api=1&query=9%20Elm%20Rd%2C%20Memphis%2C%20TN%2038103"
    )
    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)
    op = client.get("/map/operators/" + BOX).json()["groups"][0]["ops"][0]
    assert op["address"].endswith("TN 37201") and op["maps"].startswith(
        "https://www.google.com/maps/"
    )
    License.objects.filter(callsign="K4BBB").update(precision="zip", geocode_source="not_found")
    row = problems.rows(search="Elm")[0][0]
    assert "9%20Elm%20Rd" in row["maps"]


# --- moving fixes between sites (owner request 2026-12-17) ---------------------------------


def fixes_csv(
    *rows,
    header="address_key,callsign,address_as_filed,fix,corrected_address,"
    "latitude,longitude,note,by,updated",
):
    return ("\n".join([header, *rows]) + "\n").encode()


def test_fixes_export_and_import_round_trip(zips, admin_user):
    from apps.uls import transfer

    load_bytes(base_file())
    a, b = License.objects.get(callsign="K4AAA"), License.objects.get(callsign="K4BBB")
    AddressOverride.objects.create(
        raw_key=a.raw_key, address=a.address_text, action="pin",
        location=Point(-86.123456, 36.5, srid=4326), note="=SUM(A1)",
    )  # fmt: skip
    AddressOverride.objects.create(
        raw_key=b.raw_key, address=b.address_text, action="correct", corrected="9 Elm Road"
    )
    text = transfer.export_csv()
    assert "'=SUM(A1)" in text and "-86.123456" in text and "K4BBB" in text
    when = {o.raw_key: o.updated_at for o in AddressOverride.objects.all()}
    AddressOverride.objects.all().delete()  # another site: none yet
    report = transfer.import_file(text.encode(), "newer", admin_user)
    assert (report["added"], report["errors"]) == (2, [])
    pin = AddressOverride.objects.get(raw_key=a.raw_key)
    assert pin.note == "=SUM(A1)" and pin.location.x == pytest.approx(-86.123456)
    assert abs((pin.updated_at - when[a.raw_key]).total_seconds()) < 1  # time kept
    assert License.objects.get(usi=a.usi).geocode_due is not None  # queued to re-place
    again = transfer.import_file(text.encode(), "newer", admin_user)
    assert again["unchanged"] == 2 and not again["keys"]


def test_fixes_import_policies_and_errors(zips, admin_user):
    from apps.uls import transfer

    load_bytes(base_file())
    b = License.objects.get(callsign="K4BBB")
    AddressOverride.objects.create(raw_key=b.raw_key, address="x", action="hide")
    older = fixes_csv(f"{b.raw_key},,,zip,,,,,,2020-01-01T00:00:00+00:00")
    newer = fixes_csv(f"{b.raw_key},,,zip,,,,,,2099-01-01T00:00:00+00:00")
    assert transfer.import_file(older, "newer")["skipped"] == 1
    assert transfer.import_file(newer, "keep")["skipped"] == 1
    assert AddressOverride.objects.get(raw_key=b.raw_key).action == "hide"
    assert transfer.import_file(older, "file")["updated"] == 1
    assert AddressOverride.objects.get(raw_key=b.raw_key).action == "zip"
    # Hand-made rows by callsign, with mistakes reported by line.
    report = transfer.import_file(fixes_csv(
        ",k4aaa,,pin,,36.1,-86.7,post office,,",
        ",W9NONE,,pin,,36.1,-86.7,,,",
        ",K4AAA,,pin,,,,,,",
        ",K4AAA,,teleport,,,,,,",
        ",KK4BOX,,Ignored (left as it is),,,,,,",
        ",W4CLB,,correct,,,,,,",
    ))  # fmt: skip
    assert report["added"] == 2  # K4AAA's pin, KK4BOX ignored
    assert [n for n, _ in report["errors"]] == [3, 4, 5, 7]
    assert "no active license for W9NONE" in report["errors"][0][1]
    assert (
        AddressOverride.objects.get(raw_key=License.objects.get(callsign="KK4BOX").raw_key).action
        == "ignore"
    )
    assert transfer.import_file(b"name,colour\nx,y\n")["errors"][0][0] == 1


@pytest.mark.urls("spotter.urls_admin")
def test_fixes_export_and_import_pages(admin_client, zips, monkeypatch):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.uls import tasks

    queued = []
    monkeypatch.setattr(tasks.apply_fixes, "delay", lambda keys: queued.append(keys))
    load_bytes(base_file())
    a = License.objects.get(callsign="K4AAA")
    AddressOverride.objects.create(raw_key=a.raw_key, address="x", action="hide")
    export = admin_client.get("/config/uls/fixes/export/")
    assert export["Content-Type"] == "application/json"
    assert str(a.raw_key) in export.content.decode()
    csv_export = admin_client.get("/config/uls/fixes/export/?format=csv")
    assert csv_export["Content-Type"].startswith("text/csv")
    AddressOverride.objects.all().delete()
    upload = SimpleUploadedFile("fixes.json", export.content, content_type="application/json")
    admin_client.post("/config/uls/fixes/import/", {"file": upload, "policy": "newer"})
    assert AddressOverride.objects.filter(raw_key=a.raw_key, action="hide").exists()
    assert queued == [[str(a.raw_key)]]
    assert "Import fixes" in admin_client.get("/config/uls/problems/").content.decode()


def test_fixes_json_round_trip_and_checks(zips, admin_user):
    import json

    from apps.uls import transfer

    load_bytes(base_file())
    a = License.objects.get(callsign="K4AAA")
    AddressOverride.objects.create(
        raw_key=a.raw_key, address=a.address_text, action="pin",
        location=Point(-86.123456, 36.5, srid=4326), note="=exactly as typed",
    )  # fmt: skip
    doc = json.loads(transfer.export_json())
    assert doc["format"] == transfer.FORMAT and doc["version"] == 1
    fix = doc["fixes"][0]
    assert fix["latitude"] == 36.5 and fix["longitude"] == -86.123456 and fix["fix"] == "pin"
    assert fix["note"] == "=exactly as typed"  # no spreadsheet guard in JSON
    AddressOverride.objects.all().delete()
    report = transfer.import_file(json.dumps(doc).encode(), "newer", admin_user)
    assert report["added"] == 1 and not report["errors"]
    assert AddressOverride.objects.get().note == "=exactly as typed"
    # A bare list works too, and so do hand-made objects by callsign.
    bare = transfer.import_file(json.dumps([
        {"callsign": "K4BBB", "fix": "pin", "latitude": 35.1, "longitude": -90.0},
        {"callsign": "K4BBB", "fix": "pin", "latitude": "north", "longitude": -90.0},
        "nonsense",
    ]).encode())  # fmt: skip
    assert bare["added"] == 1 and [n for n, _ in bare["errors"]] == [2, 3]
    assert transfer.import_file(b"{not json")["errors"][0][1].startswith("not valid JSON")
    assert (
        "isn't an address fixes export"
        in transfer.import_file(json.dumps({"format": "something/else", "fixes": []}).encode())[
            "errors"
        ][0][1]
    )
    assert (
        "newer version"
        in transfer.import_file(
            json.dumps({"format": transfer.FORMAT, "version": 99, "fixes": []}).encode()
        )["errors"][0][1]
    )


# --- PO boxes never count inside a warning area (owner request 2026-12-17) ----------------

STREETS = [
    "PO Box 12", "P.O. Box 12", "P O Box 12", "P. O. Box 12", "p.o.box 12", "POBox 12",
    "Post Office Box 12", "POB 12", "Box 12", "PO Box #12", "123 Box Elder Rd", "12 Boxwood Dr",
    "RR 2 Box 10", "PMB 5, 100 Main St", "1 Post Rd", "9 Elm Rd", "",
]  # fmt: skip


def test_po_box_sql_agrees_with_python():
    from django.db import connection

    with connection.cursor() as cursor:
        for street in STREETS:
            cursor.execute(
                f"SELECT {normalize.po_box_sql('t.')} FROM (SELECT %s AS street, '' AS po_box) t",
                [street],
            )
            assert cursor.fetchone()[0] == normalize.is_po_box(street), street


def test_po_boxes_never_count_in_a_warning_area(zips):
    from django.contrib.gis.geos import Polygon

    from apps.uls import areas

    on()
    load_bytes(make_zip(
        [hd(1, "K4AAA"), hd(2, "K4BBB"), hd(3, "K4CCC"), hd(4, "K4DDD")],
        [en(1, "K4AAA", "A", "P. O. Box 77", "Nashville", "TN", "37201"),
         en(2, "K4BBB", "B", "", "Nashville", "TN", "37201", po="12"),
         en(3, "K4CCC", "C", "123 Main St", "Nashville", "TN", "37201"),
         en(4, "K4DDD", "D", "9 Nowhere Rd", "Nashville", "TN", "37201")],
        [],
    ))  # fmt: skip
    flags = dict(License.objects.values_list("callsign", "po_box_address"))
    assert flags == {"K4AAA": True, "K4BBB": True, "K4CCC": False, "K4DDD": False}
    warning = Polygon.from_bbox((-87.0, 36.0, -86.5, 36.5))
    inside = Point(-86.75, 36.2, srid=4326)
    # Pin the PO boxes right inside the warning: the fix moves the marker, not the rule.
    for call in ("K4AAA", "K4BBB"):
        lic = License.objects.get(callsign=call)
        AddressOverride.objects.create(
            raw_key=lic.raw_key, address=lic.address_text, action="pin", location=inside
        )
        geocode.relocate(lic.raw_key)
        lic.refresh_from_db()
        assert lic.precision == Precision.PINNED and lic.po_box_address
    License.objects.filter(callsign="K4CCC").update(location=inside, precision="address")
    License.objects.filter(callsign="K4DDD").update(location=inside, precision="zip")
    assert [x.callsign for x in areas.operators_in(warning)] == ["K4CCC"]
    with_approx = areas.operators_in(warning, include_approximate=True)
    assert sorted(x.callsign for x in with_approx) == ["K4CCC", "K4DDD"]
    # A reload keeps the flag (it comes from the FCC record, not the fix).
    load_bytes(make_zip(
        [hd(1, "K4AAA")], [en(1, "K4AAA", "A", "P. O. Box 77", "Nashville", "TN", "37201")], []
    ), full=False)  # fmt: skip
    assert License.objects.get(callsign="K4AAA").po_box_address


def test_map_popup_marks_po_boxes(client, django_user_model, placed):
    License.objects.filter(callsign="K4AAA").update(po_box_address=True)
    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)
    ops = client.get("/map/operators/" + BOX).json()["groups"][0]["ops"]
    assert {o["call"]: o["po_box"] for o in ops} == {"K4AAA": True, "W4CLB": False}


@pytest.mark.urls("spotter.urls_admin")
def test_po_boxes_link_to_their_post_office(admin_client, zips):
    from apps.uls import problems
    from apps.uls.models import post_office_maps_url

    assert post_office_maps_url("Bear", "DE", "197011234") == (
        "https://www.google.com/maps/search/?api=1&query=Bear%2C%20DE%2019701%20Post%20Office"
    )
    on()
    load_bytes(base_file())
    box = License.objects.get(callsign="KK4BOX")
    assert box.maps_link == (
        "https://www.google.com/maps/search/?api=1&query=Knoxville%2C%20TN%2037902%20Post%20Office",
        "Find the post office",
    )
    street = License.objects.get(callsign="K4AAA")
    assert street.maps_link[1] == "Google Maps" and "Main" in street.maps_link[0]
    # Address problems (a PO box whose ZIP has no centre is listed) and the fix page.
    License.objects.filter(pk=box.pk).update(precision="none", geocode_source="po_box")
    row = problems.rows(search="Knoxville")[0][0]
    assert row["maps_label"] == "Find the post office" and "Post%20Office" in row["maps"]
    page = admin_client.get(f"/config/uls/address/{box.raw_key}/").content.decode()
    assert "Find the post office" in page and "Knoxville%2C%20TN%2037902%20Post%20Office" in page


# --- pasted coordinates (owner request 2026-12-17) -----------------------------------------


@pytest.mark.parametrize("text,expected", [
    ("39.15804, -75.52317", (39.15804, -75.52317)),
    ("39.15804 -75.52317", (39.15804, -75.52317)),
    ("(39.15804, -75.52317)", (39.15804, -75.52317)),
    ("39°09'28.9\"N 75°31'23.4\"W", (39.158028, -75.523167)),
    ("33°45'S 151°12'E", (-33.75, 151.2)),
    ("https://www.google.com/maps/place/X/@39.1580412,-75.5231768,17z", (39.1580412, -75.5231768)),
    ("https://maps.google.com/?q=39.15,-75.52", (39.15, -75.52)),
    ("hello", None), ("95, 10", None), ("", None), ("39.1", None),
])  # fmt: skip
def test_pasted_coordinates(text, expected):
    from apps.uls import coords

    got = coords.parse(text)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected, abs=1e-6)


@pytest.mark.urls("spotter.urls_admin")
def test_pin_from_pasted_coordinates(admin_client, zips):
    on()
    load_bytes(base_file())
    b = License.objects.get(callsign="K4BBB")
    admin_client.post(
        f"/config/uls/address/{b.raw_key}/", {"action": "pin", "coords": "35.149, -90.049"}
    )
    b.refresh_from_db()
    assert b.precision == Precision.PINNED and b.location.y == pytest.approx(35.149)
    a = License.objects.get(callsign="K4AAA")
    admin_client.post("/config/uls/problems/pin/", {
        "keys": [str(a.raw_key)], "coords": "36°09'36\"N 86°46'48\"W",
    })  # fmt: skip
    a.refresh_from_db()
    assert a.location.y == pytest.approx(36.16) and a.location.x == pytest.approx(-86.78)
    page = admin_client.post(
        f"/config/uls/address/{b.raw_key}/", {"action": "pin", "coords": "not here"}, follow=True
    ).content.decode()
    assert "paste coordinates to place the pin first" in page


# --- fixed addresses skip geocoding; interrupted runs (owner request 2026-12-17) ------------


@respx.mock
def test_fixed_addresses_skip_the_geocoders(zips):
    on()
    load_bytes(base_file())
    a, b = License.objects.get(callsign="K4AAA"), License.objects.get(callsign="K4BBB")
    AddressOverride.objects.create(
        raw_key=a.raw_key, address="x", action="pin", location=Point(-86.7, 36.1, srid=4326)
    )
    # A correction from another site, not cached here: one single lookup, not the batch.
    AddressOverride.objects.create(
        raw_key=b.raw_key, address="x", action="correct", corrected="9 Elm Road, Memphis, TN"
    )
    now = timezone.now()
    cfg = config.get()
    assert set(geocode.fixes_due(cfg, now).values_list("callsign", flat=True)) == {"K4AAA", "K4BBB"}
    assert "K4AAA" not in set(geocode.scope(cfg, now).values_list("callsign", flat=True))
    batch = respx.post(CENSUS).mock(side_effect=census_reply)
    one = respx.get(
        url__startswith="https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
    ).respond(json={"result": {"addressMatches": [{"coordinates": {"x": -90.04, "y": 35.14}}]}})
    seen = []
    counts, _ = geocode.run(progress=seen.append)
    sent = batch.calls[0].request.content.decode()
    assert "RADIO" in sent and "MAIN" not in sent and "ELM" not in sent  # no fixed ones
    assert one.call_count == 1 and seen  # progress reported per chunk
    a.refresh_from_db(), b.refresh_from_db()
    assert a.precision == Precision.PINNED and a.geocode_source == "override"
    assert b.precision == Precision.ADDRESS and b.geocode_source == "override"
    assert a.geocode_due is None and b.geocode_due is None
    # Reloaded with the same address: still the fix, still no geocoder.
    License.objects.filter(pk=b.pk).update(geocode_due=timezone.now())
    geocode.run()
    assert one.call_count == 1  # from the cache now
    assert counts["remaining"] == 0


def test_interrupted_runs_are_marked_and_the_lock_is_short():
    import redis
    from django.conf import settings

    on()
    stale = Run.objects.create(kind="geocode", started_at=timezone.now())
    jobs.run_now("geocode")  # takes the lock: nothing else can be running
    stale.refresh_from_db()
    assert stale.status == "failed" and stale.error.startswith("Interrupted")
    client = redis.Redis.from_url(settings.REDIS_URL)
    with jobs._Lock() as lock:
        assert 0 < client.ttl(jobs.LOCK) <= 30 * 60
        client.expire(jobs.LOCK, 5)
        lock.renew()
        assert client.ttl(jobs.LOCK) > 60
    assert not jobs.running()


def test_grouping_can_be_turned_off(client, django_user_model, placed, monkeypatch):
    from apps.uls import views

    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)
    assert "clusters" in client.get("/map/operators/?bbox=-100,25,-70,45").json()
    config.save(grouping=False)
    wide = client.get("/map/operators/?bbox=-100,25,-70,45").json()
    assert "clusters" not in wide and wide["truncated"] is False
    assert sum(len(g["ops"]) for g in wide["groups"]) == 2
    monkeypatch.setattr(views, "MAX_ROWS", 1)
    busy = client.get("/map/operators/" + BOX).json()
    assert "clusters" not in busy and busy["truncated"] is True


@pytest.mark.urls("spotter.urls_admin")
def test_grouping_setting_on_the_page(admin_client):
    page = admin_client.get("/config/uls/").content.decode()
    assert "group operators as" in page and "ZIP codes from" in page
    admin_client.post("/config/uls/save/", {
        "enabled": "on", "amateur": "on", "states": ["TN"], "grouping": "bubbles",
        "zip_zoom": "9", "marker_zoom": "12",
    })  # fmt: skip
    cfg = config.get()
    assert (cfg["grouping"], cfg["zip_zoom"], cfg["marker_zoom"]) == ("bubbles", 9, 12)
    admin_client.post("/config/uls/save/", {
        "enabled": "on", "amateur": "on", "states": ["TN"], "grouping": "areas",
        "zip_zoom": "11", "marker_zoom": "8",
    })  # fmt: skip
    cfg = config.get()
    assert cfg["grouping"] == "areas" and cfg["marker_zoom"] == cfg["zip_zoom"] == 11
    config.save(grouping=False)  # the earlier on/off setting still reads
    assert config.get()["grouping"] == "off"


@pytest.mark.urls("spotter.urls_admin")
def test_load_boundaries_form_is_in_the_page_body(admin_client):
    """The button's form must be in the body: inside <title> it's only text, and does nothing."""
    page = admin_client.get("/config/uls/").content.decode()
    head, body = page.split("</title>", 1)
    assert 'id="load-areas"' not in head
    assert 'id="load-areas"' in body and 'form="load-areas"' in body
    assert "<title>FCC ULS Data ·" in head


# --- shaded counties and ZIP codes (owner request 2026-12-17) ------------------------------


def square(west, south, size=0.5):
    e, n = west + size, south + size
    return {"type": "Polygon", "coordinates": [[[west, south], [e, south], [e, n], [west, n],
                                                 [west, south]]]}  # fmt: skip


def boundary_file(tmp_path, name, features):
    import json

    path = tmp_path / f"{name}.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": props, "geometry": geometry}
        for props, geometry in features
    ]}))  # fmt: skip
    return str(path)


@pytest.fixture
def areas(tmp_path):
    from apps.uls import boundaries

    counties = boundary_file(tmp_path, "county", [
        ({"GEOID": "47037", "NAMELSAD": "Davidson County", "STUSPS": "TN"}, square(-87.0, 36.0)),
        ({"GEOID": "47157", "NAMELSAD": "Shelby County", "STUSPS": "TN"}, square(-90.3, 35.0)),
    ])  # fmt: skip
    zips = boundary_file(tmp_path, "zip", [
        ({"ZCTA5CE20": "37201"}, square(-87.0, 36.0, 0.25)),
        ({"ZCTA5CE20": "38103"}, square(-90.3, 35.0, 0.25)),
    ])  # fmt: skip
    assert boundaries.load("county", counties, minimum=0) == 2
    assert boundaries.load("zip", zips, minimum=0) == 2
    return boundaries


def test_boundaries_load_and_place_licenses(areas, placed):
    from apps.uls.models import Area

    assert areas.loaded() == {"county": 2, "zip": 2} and areas.ready()
    assert Area.objects.get(code="47037").name == "Davidson County, TN"
    assert Area.objects.filter(geom_coarse__isnull=False).count() == 4
    License.objects.filter(callsign="K4BBB").update(
        location=Point(-80.0, 30.0, srid=4326), precision="address"
    )
    assert areas.assign() > 0
    places = dict(License.objects.exclude(location=None).values_list("callsign", "area_county"))
    assert places == {"K4AAA": "47037", "W4CLB": "47037", "KK4BOX": "47037", "K4BBB": ""}
    assert License.objects.get(callsign="K4AAA").area_zip == "37201"
    assert areas.assign() == 0  # nothing moved since


def test_layer_shows_counties_then_zip_codes_then_markers(client, django_user_model, areas, placed):
    config.save(grouping="areas", zip_zoom=8, marker_zoom=10, show_approximate=True)
    areas.assign()
    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)

    def get(z, box="-100,25,-70,45", svc=""):
        return client.get(f"/map/operators/?bbox={box}&z={z}{svc}").json()

    county = get(6)
    assert county["level"] == "county" and county["max"] == 3
    assert [(a["name"], a["n"]) for a in county["areas"]] == [("Davidson County, TN", 3)]
    assert county["areas"][0]["geometry"]["type"] in ("Polygon", "MultiPolygon")
    zipped = get(9)
    assert zipped["level"] == "zip" and zipped["areas"][0]["name"] == "ZIP 37201"
    near = get(11, box="-87.5,35.5,-86,36.5")
    assert "areas" not in near and sum(len(g["ops"]) for g in near["groups"]) == 3
    assert get(11)["level"] == "zip"  # zoomed in but too wide for single markers
    assert get(6, svc="&svc=gmrs")["areas"] == []
    # A fix moves an operator: the counts follow (the cache is refreshed).
    lic = License.objects.get(callsign="W4CLB")
    AddressOverride.objects.create(
        raw_key=lic.raw_key, address="x", action="pin", location=Point(-90.1, 35.1, srid=4326)
    )
    geocode.relocate(lic.raw_key)
    names = {a["name"]: a["n"] for a in get(6)["areas"]}
    assert names == {"Davidson County, TN": 2, "Shelby County, TN": 1}


def test_admin_show_as_whatever_the_zoom(client, django_user_model, admin_user, areas, placed,
                                         monkeypatch):  # fmt: skip
    """An administrator can ask for counties, ZIP codes or single operators at any zoom
    (owner request 2026-12-18); anyone else gets Config's rules."""
    from apps.uls import views

    config.save(grouping="areas", zip_zoom=8, marker_zoom=10, show_approximate=True)
    areas.assign()

    def get(view, z, box="-100,25,-70,45"):
        return client.get(f"/map/operators/?bbox={box}&z={z}&view={view}").json()

    viewer = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(viewer)
    assert get("points", 4)["level"] == "county"  # not an administrator: ignored
    assert views.map_config(viewer)["ulsAdmin"] is False

    client.force_login(admin_user)
    assert views.map_config(admin_user)["ulsAdmin"] is True
    zipped = get("zip", 3)  # ZIP codes zoomed right out
    assert zipped["forced"] and zipped["level"] == "zip"
    assert [a["name"] for a in zipped["areas"]] == ["ZIP 37201"]
    county = get("county", 14, box="-87.5,35.5,-86,36.5")  # counties zoomed right in
    assert county["level"] == "county" and county["areas"][0]["n"] == 3
    monkeypatch.setattr(views, "MAX_ROWS", 1)  # single operators past the usual limit
    points = get("points", 3)
    assert "areas" not in points and "clusters" not in points
    assert sum(len(g["ops"]) for g in points["groups"]) == 3 and not points["truncated"]
    assert get("", 3)["level"] == "county"  # Automatic: Config's rules
    from apps.uls.models import Area

    Area.objects.filter(kind="zip").delete()
    assert get("zip", 9)["noAreas"] is True


def test_zoomed_out_shapes_are_simplified_more(areas):
    assert areas._tolerance("zip", 12) == 0  # the stored copy is fine-grained enough
    assert areas._tolerance("zip", 3) > areas._tolerance("zip", 6) > 0


# --- license counts by county and district (owner request 2026-12-18) -----------------------


def test_license_counts_by_county_and_district(client, django_user_model, areas, placed):
    from apps.alerts.models import Zone
    from apps.nets.models import District, DistrictCounty, Organization
    from apps.uls import counts

    License.objects.filter(callsign="KK4BOX").update(service="gmrs")
    areas.assign()
    rows = counts.by_county()
    assert [(r["name"], r["amateur"], r["gmrs"], r["total"]) for r in rows] == [
        ("Davidson County", 2, 1, 3)
    ]
    assert counts.by_county("KY") == []

    for ugc, name in (("TNC037", "Davidson"), ("TNC157", "Shelby"), ("CTC001", "Fairfield")):
        Zone.objects.create(ugc=ugc, name=name, zone_type="county", state=ugc[:2])
    ares = Organization.objects.create(name="State ARES")
    mid = District.objects.create(organization=ares, name="Middle", code="D5")
    west = District.objects.create(organization=ares, name="West")
    for d, ugc in ((mid, "TNC037"), (west, "TNC157"), (west, "CTC001")):
        DistrictCounty.objects.create(district=d, organization=ares, county_id=ugc)
    [org] = counts.by_district()
    assert (org["amateur"], org["gmrs"], org["total"]) == (2, 1, 3)
    middle, western = org["districts"]
    assert (middle["district"].name, middle["total"], middle["unmatched"]) == ("Middle", 3, 0)
    assert western["total"] == 0 and western["unmatched"] == 1  # CT's zone has no county
    assert counts._zone_key("TNZ037") is None

    # On the public site, under Statistics: public (owner request 2026-12-18), sortable.
    page = client.get("/stats/licenses/").content.decode()
    assert "Davidson County</td><td>TN" in page and "sortable" in page
    assert "sortable-table.js" in page
    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)
    page = client.get("/stats/licenses/").content.decode()
    assert "Davidson County</td><td>TN" in page and ">Licenses</a>" in page
    assert client.get("/stats/").url.endswith("/stats/nets/")  # the first public tab
    page = client.get("/stats/licenses/?by=district").content.decode()
    assert "D5 · Middle" in page and "1 unmatched" in page
    csv_text = client.get("/stats/licenses.csv?by=district").content.decode()
    assert "State ARES,Middle,(all),,2,1,3" in csv_text
    csv_text = client.get("/stats/licenses.csv?state=TN").content.decode()
    assert "Davidson County,TN,47037,2,1,3" in csv_text
    config.save(audience="admins")  # the map layer's audience doesn't matter here
    assert client.get("/stats/licenses/").status_code == 200
    config.save(enabled=False)  # but with the FCC data off there's nothing to show
    assert client.get("/stats/licenses/").status_code == 403


def test_areas_fall_back_to_bubbles_until_loaded(client, django_user_model, placed):
    config.save(grouping="areas")
    user = django_user_model.objects.create_user("viewer", password="x")
    client.force_login(user)
    data = client.get("/map/operators/?bbox=-100,25,-70,45&z=6").json()
    assert "clusters" in data and "areas" not in data


def test_moving_address_clears_its_areas(areas, placed):
    areas.assign()
    load_bytes(base_file("10 Oak Rd"))  # K4BBB's filed address changes
    b = License.objects.get(callsign="K4BBB")
    assert b.location is None and b.area_county is None


def test_boundary_files_must_look_complete(tmp_path):
    from apps.uls import boundaries

    one = boundary_file(tmp_path, "county", [
        ({"GEOID": "47037", "NAMELSAD": "Davidson County", "STUSPS": "TN"}, square(-87, 36)),
    ])  # fmt: skip
    with pytest.raises(boundaries.BoundaryError):
        boundaries.load("county", one)


@pytest.mark.urls("spotter.urls_admin")
def test_load_boundaries_button(admin_client, monkeypatch):
    from apps.uls import tasks

    sent = []
    monkeypatch.setattr(tasks.load_areas, "delay", lambda uid: sent.append(uid))
    admin_client.post("/config/uls/run/", {"kind": "areas"})
    assert len(sent) == 1
    assert "Load the boundaries" in admin_client.get("/config/uls/").content.decode()


# --- stopping runs, the boundaries lock, ZIP centres (owner requests 2026-12-17) -----------


def test_stop_ends_geocoding_after_the_batch(zips, monkeypatch):
    on()
    load_bytes(base_file())
    monkeypatch.setattr(geocode, "CHUNK", 1)
    asked = []

    def stop():
        asked.append(1)
        return len(asked) > 3  # let a chunk through, then stop

    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        counts, _ = geocode.run(should_stop=stop)
    assert counts["stopped"] is True and counts["done"] >= 1 and counts["remaining"] > 0


def test_stop_and_release_from_config(admin_user, zips):
    import redis
    from django.conf import settings

    on()
    load_bytes(base_file())
    jobs.request_stop(admin_user)
    jobs.geocode_due()  # nothing done: stopped at once
    run = Run.objects.get(kind="geocode")
    assert run.status == "ok" and "Stopped by admin" in run.error
    assert License.objects.filter(geocode_due__isnull=False).exists()
    # A stuck run whose worker is gone: Release frees the lock and marks it stopped.
    client = redis.Redis.from_url(settings.REDIS_URL)
    client.set(jobs.LOCK, "1", ex=600)
    stuck = Run.objects.create(kind="geocode", started_at=timezone.now())
    jobs.release(admin_user)
    stuck.refresh_from_db()
    assert not jobs.running() and stuck.status == "failed" and "Released by admin" in stuck.error
    # The next run starts fresh (an old Stop doesn't stop it).
    with jobs._Lock():
        assert not jobs.stop_requested()


@pytest.mark.urls("spotter.urls_admin")
def test_stop_buttons(admin_client):
    import redis
    from django.conf import settings

    on()
    redis.Redis.from_url(settings.REDIS_URL).set(jobs.LOCK, "1", ex=600)
    page = admin_client.get("/config/uls/").content.decode()
    assert ">Stop<" in page and "Release a stuck job" in page
    admin_client.post("/config/uls/stop/")
    assert jobs.stop_requested()
    assert "Stopping after the current batch" in admin_client.get("/config/uls/").content.decode()
    admin_client.post("/config/uls/stop/", {"release": "1"})
    assert not jobs.running()


@pytest.mark.urls("spotter.urls_admin")
def test_release_shows_for_a_run_whose_worker_went_away(admin_client):
    on()
    page = admin_client.get("/config/uls/").content.decode()
    assert "Release a stuck job" not in page and 'hx-trigger="every 60s"' in page
    # No lock held: its worker is gone.
    run = Run.objects.create(kind="geocode", status="running", started_at=timezone.now())
    page = admin_client.get("/config/uls/").content.decode()
    assert "Release a stuck job" in page and "nothing is working on it" in page
    assert ">Stop<" not in page
    admin_client.post("/config/uls/stop/", {"release": "1"})
    run.refresh_from_db()
    assert run.status == "failed" and "Released by" in run.error


def test_boundaries_load_while_geocoding_runs(tmp_path, monkeypatch):
    from apps.uls import boundaries

    def fake(kind):
        return 1

    monkeypatch.setattr(boundaries, "download_and_load", fake)
    with jobs._Lock():  # a geocoding run is going
        assert jobs.load_areas()["county"] == 1
    assert Run.objects.get(kind="areas").status == "ok"


def test_geocode_time_setting_and_any_zoom_default():
    assert config.get()["min_zoom"] == 0 and config.get()["geocode_minutes"] == 20
    config.save(geocode_minutes=5)
    assert config.get()["geocode_minutes"] == 5
    config.save(geocode_minutes=7)
    assert config.get()["geocode_minutes"] == 20


def test_the_census_job_loads_missing_zip_centres(monkeypatch):
    from apps.core import tasks, zipcodes

    calls = []
    monkeypatch.setattr(zipcodes, "load", lambda *a, **k: calls.append(1) or 33791)
    assert tasks.census_check() == 33791
    ZipCentroid.objects.create(zip_code="37902", location=Point(-83.92, 35.96, srid=4326))
    assert tasks.census_check() == 0 and calls == [1]  # there now: nothing to do


def test_uls_notices_new_zip_centres_and_requeues_unplaced():
    from apps.core import zipcodes

    on()
    load_bytes(base_file())
    License.objects.update(precision="none", geocode_source="po_box", geocode_due=None)
    assert jobs.notice_zip_centres() == 0  # never loaded: nothing to notice
    zipcodes.load(data=_gazetteer())
    assert jobs.notice_zip_centres() == 4
    assert not License.objects.filter(geocode_due=None).exists()
    License.objects.update(geocode_due=None)
    assert jobs.notice_zip_centres() == 0  # already seen
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        License.objects.update(geocode_due=timezone.now())
        geocode.run()
    assert License.objects.get(callsign="KK4BOX").precision == Precision.ZIP


def _gazetteer():
    import zipfile as zf

    lines = ["GEOID\tALAND\tAWATER\tINTPTLAT\tINTPTLONG"]
    lines += [f"{30000 + i:05d}\t0\t0\t35.0\t-85.0" for i in range(1200)]
    lines += ["37902\t0\t0\t35.96\t-83.92", "37201\t0\t0\t36.16\t-86.78"]
    buf = io.BytesIO()
    with zf.ZipFile(buf, "w") as z:
        z.writestr("gaz.txt", "\n".join(lines))
    return buf.getvalue()
