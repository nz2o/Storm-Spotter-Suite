"""Manual lookups from Address problems: ticked addresses sent to another geocoder (Geocodio,
Census, Nominatim, TIGER), cached like any other answer (owner request 2026-12-22)."""

import json

import httpx
import pytest
import respx
from django.conf import settings

from apps.core.models import SiteSetting
from apps.uls import config, geocode, manual
from apps.uls.models import Geocode, License, Precision, Run

from .test_uls import CENSUS, base_file, census_reply, load_bytes, on, zips  # noqa: F401

pytestmark = pytest.mark.django_db
GEOCODIO = f"{settings.GEOCODER_GEOCODIO_URL}/geocode"
PHOTON = f"{settings.GEOCODER_PHOTON_URL}/api"
GEOAPIFY = f"{settings.GEOCODER_GEOAPIFY_URL}/geocode/search"


@pytest.fixture(autouse=True)
def no_photon_spacing(monkeypatch):
    monkeypatch.setattr(geocode, "_photon_turn", lambda: None)


@pytest.fixture(autouse=True)
def fresh_quota():
    keys = [manual.QUOTA_KEY.format(n, manual._today()) for n in config.KEYED]
    manual._redis().delete(*keys)
    yield
    manual._redis().delete(*keys)


@pytest.fixture
def waiting(zips):  # noqa: F811
    """K4BBB's "9 Elm Rd" wasn't found by Census: on Address problems at its ZIP centre."""
    on()
    load_bytes(base_file())
    with respx.mock:
        respx.post(CENSUS).mock(side_effect=census_reply)
        geocode.run()
    b = License.objects.get(callsign="K4BBB")
    assert b.precision == Precision.ZIP
    return b


def answer(*results):
    return {"results": [{"query": "x", "response": {"results": list(r)}} for r in results]}


def hit(lat=35.14, lng=-90.04, kind="rooftop", accuracy=1):
    return {"location": {"lat": lat, "lng": lng}, "accuracy": accuracy,
            "accuracy_type": kind, "formatted_address": "9 Elm Rd, Memphis, TN 38103"}  # fmt: skip


def test_geocodio_batch_keeps_good_matches_only():
    rows = [("0", "9 Elm Rd", "Memphis", "TN", "38103"), ("1", "1 X St", "Y", "TN", "37201"),
            ("2", "2 Z St", "Y", "TN", "37201"), ("3", "3 Q St", "Y", "TN", "37201")]  # fmt: skip
    with respx.mock:
        route = respx.post(GEOCODIO).respond(json=answer(
            [hit()], [hit(kind="place")], [hit(accuracy=0.5)], []))  # fmt: skip
        found = geocode.geocodio_batch(rows, "secret-key")
    assert found == {"0": (35.14, -90.04, "9 Elm Rd, Memphis, TN 38103")}
    sent = route.calls[0].request
    assert sent.headers["Authorization"] == "Bearer secret-key"
    assert "secret-key" not in str(sent.url)  # never in a URL (logs)
    assert json.loads(sent.content)[0] == "9 Elm Rd, Memphis, TN 38103"


def test_geocodio_errors_say_why():
    with respx.mock:
        respx.post(GEOCODIO).respond(403, json={"error": "Invalid API key"})
        with pytest.raises(geocode.GeocoderDown, match="HTTP 403: Invalid API key"):
            geocode.geocodio_batch([("0", "1 St", "X", "TN", "37201")], "bad")


def test_key_is_stored_encrypted():
    config.set_api_key("geocodio", "abc123")
    row = SiteSetting.objects.get(key=config.API_KEY_ROWS["geocodio"])
    assert row.is_secret and "abc123" not in json.dumps(row.value)
    assert config.api_key("geocodio") == "abc123"
    config.set_api_key("geocodio", "")
    assert config.api_key("geocodio") == ""


def test_lookup_caches_and_moves_the_licenses(waiting):
    config.set_api_key("geocodio", "k")
    with respx.mock:
        route = respx.post(GEOCODIO).respond(json=answer([hit()]))
        counts = manual.look_up([waiting.raw_key], "geocodio")
    assert counts["sent"] == 1 and counts["found"] == 1 and route.call_count == 1
    waiting.refresh_from_db()
    assert waiting.precision == Precision.ADDRESS and waiting.geocode_source == "geocodio"
    assert round(waiting.location.y, 2) == 35.14 and waiting.geocode_due is None
    g = Geocode.objects.get(norm_key=waiting.norm_key)
    assert g.provider == "geocodio" and g.retry_after is None and g.matched.startswith("9 Elm")
    assert manual.used("geocodio") == 1
    # Asked again: answered from the cache, Geocodio isn't asked.
    with respx.mock:
        again = manual.look_up([waiting.raw_key], "geocodio")
    assert again["sent"] == 0 and again["cached"] == 1
    # And the regular geocoding pass keeps it.
    License.objects.filter(pk=waiting.pk).update(geocode_due="2000-01-01T00:00Z")
    geocode.run()
    waiting.refresh_from_db()
    assert waiting.precision == Precision.ADDRESS


def test_a_miss_changes_nothing(waiting):
    before = Geocode.objects.get(norm_key=waiting.norm_key)
    with respx.mock:
        respx.post(CENSUS).respond(text='"0","x","No_Match"')
        counts = manual.look_up([waiting.raw_key], "census")
    assert counts["found"] == 0 and counts["sent"] == 1
    after = Geocode.objects.get(norm_key=waiting.norm_key)
    assert after.location is None and after.retry_after == before.retry_after
    waiting.refresh_from_db()
    assert waiting.precision == Precision.ZIP


def test_the_daily_limit_stops_geocodio(waiting):
    config.set_api_key("geocodio", "k")
    config.save(geocodio_daily=100)
    manual._use("geocodio", 100)
    assert manual.left("geocodio") == 0
    with pytest.raises(manual.ManualLookupError, match="limit"):
        manual.look_up([waiting.raw_key], "geocodio")


def test_po_boxes_and_fixed_addresses_arent_sent(waiting):
    box = License.objects.get(callsign="KK4BOX")
    counts = manual.look_up([box.raw_key], "census")
    assert counts["skipped"] == 1 and counts["addresses"] == 0 and counts["sent"] == 0


def test_providers_offered():
    assert [v for v, _ in manual.providers()] == ["census", "photon", "nominatim"]
    config.set_api_key("geocodio", "k")
    labels = dict(manual.providers())
    assert "2,500 left today" in labels["geocodio"]


@pytest.mark.urls("spotter.urls_admin")
def test_ticked_addresses_are_looked_up_from_the_page(admin_client, waiting):
    config.set_api_key("geocodio", "k")
    page = admin_client.get("/config/uls/problems/").content.decode()
    assert "Look up ticked with" in page and "Geocodio (2,500 left today)" in page
    with respx.mock:
        respx.post(GEOCODIO).respond(json=answer([hit()]))
        admin_client.post("/config/uls/problems/bulk/", {
            "do": "lookup", "geocoder": "geocodio", "keys": [str(waiting.raw_key)],
        })  # fmt: skip
    run = Run.objects.get(kind=Run.Kind.LOOKUP)
    assert run.status == Run.Status.OK and run.counts["found"] == 1
    waiting.refresh_from_db()
    assert waiting.geocode_source == "geocodio"
    assert "9 Elm Rd" not in admin_client.get("/config/uls/problems/").content.decode()
    jobs_panel = admin_client.get("/config/uls/").content.decode()
    assert "Manual lookup" in jobs_panel and "1 of 1 sent found" in jobs_panel


@pytest.mark.urls("spotter.urls_admin")
def test_a_failed_lookup_is_recorded(admin_client, waiting):
    config.set_api_key("geocodio", "k")
    with respx.mock:
        respx.post(GEOCODIO).mock(side_effect=httpx.ConnectError("down"))
        admin_client.post("/config/uls/problems/bulk/", {
            "do": "lookup", "geocoder": "geocodio", "keys": [str(waiting.raw_key)],
        })  # fmt: skip
    run = Run.objects.get(kind=Run.Kind.LOOKUP)
    assert run.status == Run.Status.FAILED and "Geocodio: ConnectError" in run.error


@pytest.mark.urls("spotter.urls_admin")
def test_config_saves_the_key_and_limit(admin_client):
    admin_client.post("/config/uls/save/", {
        "enabled": "on", "amateur": "on", "geocodio_key": " newkey ", "geocodio_daily": "500",
    })  # fmt: skip
    assert config.api_key("geocodio") == "newkey" and config.get()["geocodio_daily"] == 500
    page = admin_client.get("/config/uls/").content.decode()
    assert "newkey" not in page and "leave blank to keep it" in page
    admin_client.post("/config/uls/save/", {"enabled": "on", "amateur": "on"})
    assert config.api_key("geocodio") == "newkey"  # blank keeps it
    admin_client.post(
        "/config/uls/save/", {"enabled": "on", "amateur": "on", "geocodio_clear": "on"}
    )
    assert config.api_key("geocodio") == ""


# --- Photon (no key) ----------------------------------------------------------------------


def photon(house="9", postcode="38103", country="US", lon=-90.04, lat=35.14):
    return {"features": [{"geometry": {"coordinates": [lon, lat]}, "properties": {
        "countrycode": country, "housenumber": house, "street": "Elm Road", "city": "Memphis",
        "state": "Tennessee", "postcode": postcode}}]}  # fmt: skip


def test_photon_takes_house_level_us_matches_only():
    with respx.mock:
        route = respx.get(PHOTON).respond(json=photon())
        assert geocode.photon_one("9 Elm Rd", "Memphis", "TN", "38103") == (
            35.14, -90.04, "9 Elm Road Memphis Tennessee 38103")  # fmt: skip
        assert route.calls[0].request.url.params["layer"] == "house"
        route.respond(json=photon(house=""))
        assert geocode.photon_one("9 Elm Rd", "Memphis", "TN", "38103") is None  # a street
        route.respond(json=photon(postcode="90210"))
        assert geocode.photon_one("9 Elm Rd", "Memphis", "TN", "38103") is None  # elsewhere
        route.respond(json=photon(country="CA"))
        assert geocode.photon_one("9 Elm Rd", "Memphis", "TN", "38103") is None


def test_photon_lookup_caches_and_moves(waiting):
    with respx.mock:
        respx.get(PHOTON).respond(json=photon())
        counts = manual.look_up([waiting.raw_key], "photon")
    assert counts["found"] == 1
    waiting.refresh_from_db()
    assert waiting.geocode_source == "photon" and waiting.precision == Precision.ADDRESS
    assert Geocode.objects.get(norm_key=waiting.norm_key).provider == "photon"


def test_one_by_one_keeps_what_it_found_when_it_fails():
    calls = []

    def lookup(rid, *_row):
        calls.append(rid)
        if rid == "1":
            raise httpx.ConnectError("down")
        return (1.0, 2.0, "")

    rows = [("0", "a"), ("1", "b"), ("2", "c")]
    matches, sent = manual._one_by_one("Photon", rows, lookup)
    assert matches == {"0": (1.0, 2.0, "")} and sent == rows[:1] and calls == ["0", "1"]
    with pytest.raises(manual.ManualLookupError, match="Photon: ConnectError"):
        manual._one_by_one("Photon", rows[1:], lookup)


# --- Geoapify (free key) ------------------------------------------------------------------


def geoapify(kind="building", confidence=1, postcode="38103"):
    return {"results": [{"lat": 35.14, "lon": -90.04, "result_type": kind, "country_code": "us",
                         "postcode": postcode, "formatted": "9 Elm Road, Memphis, TN 38103",
                         "rank": {"confidence": confidence}}]}  # fmt: skip


def test_geoapify_takes_building_matches_only():
    with respx.mock:
        route = respx.get(GEOAPIFY).respond(json=geoapify())
        assert geocode.geoapify_one("9 Elm Rd", "Memphis", "TN", "38103", "k") == (
            35.14, -90.04, "9 Elm Road, Memphis, TN 38103")  # fmt: skip
        assert route.calls[0].request.url.params["filter"] == "countrycode:us"
        for bad in (geoapify(kind="street"), geoapify(confidence=0.5),
                    geoapify(postcode="90210")):  # fmt: skip
            route.respond(json=bad)
            assert geocode.geoapify_one("9 Elm Rd", "Memphis", "TN", "38103", "k") is None


def test_geoapify_errors_never_show_the_key():
    with respx.mock:
        respx.get(GEOAPIFY).respond(401, json={"message": "Invalid apiKey secret-k"})
        with pytest.raises(geocode.GeocoderDown) as err:
            geocode.geoapify_one("9 Elm Rd", "Memphis", "TN", "38103", "secret-k")
    assert "HTTP 401" in str(err.value) and "secret-k" not in str(err.value)


def test_geoapify_lookup_counts_against_its_day(waiting):
    config.set_api_key("geoapify", "k")
    assert "Geoapify (3,000 left today)" in dict(manual.providers()).values()
    with respx.mock:
        respx.get(GEOAPIFY).respond(json=geoapify())
        counts = manual.look_up([waiting.raw_key], "geoapify")
    assert counts["found"] == 1 and manual.used("geoapify") == 1
    waiting.refresh_from_db()
    assert waiting.geocode_source == "geoapify"
    config.save(geoapify_daily=500)
    manual._use("geoapify", 499)
    assert manual.left("geoapify") == 0


@pytest.mark.urls("spotter.urls_admin")
def test_geoapify_key_in_config(admin_client):
    admin_client.post("/config/uls/save/", {
        "enabled": "on", "amateur": "on", "geoapify_key": "gk-123", "geoapify_daily": "1000",
    })  # fmt: skip
    assert config.api_key("geoapify") == "gk-123" and config.get()["geoapify_daily"] == 1000
    assert config.api_key("geocodio") == ""
    page = admin_client.get("/config/uls/").content.decode()
    assert "Geoapify API key" in page and "gk-123" not in page


def test_map_pop_ups_credit_geoapify(client, django_user_model):
    from django.contrib.gis.geos import Point

    on()
    load_bytes(base_file())
    License.objects.filter(callsign="K4AAA").update(
        location=Point(-86.78, 36.16, srid=4326), precision="address", geocode_source="geoapify"
    )
    License.objects.filter(callsign="K4BBB").update(
        location=Point(-86.5, 36.0, srid=4326), precision="address", geocode_source="census"
    )
    client.force_login(django_user_model.objects.create_user("viewer", password="x"))
    groups = client.get("/map/operators/?bbox=-87.5,35.5,-86,36.5").json()["groups"]
    credit = {g["ops"][0]["call"]: g.get("credit") for g in groups}
    assert credit == {"K4AAA": "geoapify", "K4BBB": None}


# --- Address problems pages ---------------------------------------------------------------


def many_problems(n):
    import uuid

    on()
    load_bytes(base_file())
    lic = License.objects.get(callsign="K4AAA")
    for i in range(n):
        lic.usi, lic.raw_key, lic.norm_key = 1000 + i, uuid.uuid4(), None
        lic.callsign, lic.street = f"K4X{i:03d}"[:10], f"{i:03d} Test St"
        lic.precision, lic.geocode_source, lic.location = Precision.ZIP, "not_found", None
        lic.save(force_insert=True)


def test_rows_take_an_offset():
    from apps.uls import problems

    many_problems(5)
    first, total = problems.rows(limit=2)
    second, _ = problems.rows(limit=2, offset=2)
    assert total >= 5 and len(first) == 2 and not {r["raw_key"] for r in first} & {
        r["raw_key"] for r in second}  # fmt: skip


@pytest.mark.urls("spotter.urls_admin")
def test_problems_page_has_pages(admin_client):
    many_problems(120)
    page = admin_client.get("/config/uls/problems/?per=50&sort=address").content.decode()
    assert "1–50 shown" in page and "page 1 of 3" in page and "Next ›" in page
    assert page.count('name="keys" value=') == 50 + 50  # tick box and single-row form
    third = admin_client.get("/config/uls/problems/?per=50&page=3").content.decode()
    assert "page 3 of 3" in third and "‹ Previous" in third and "Next ›" not in third
    past = admin_client.get("/config/uls/problems/?per=50&page=99").content.decode()
    assert "page 3 of 3" in past  # past the end: the last page
    assert "page 1 of 1" not in admin_client.get("/config/uls/problems/?per=500").content.decode()
    bad = admin_client.get("/config/uls/problems/?per=7&page=x").content.decode()
    assert "1–200 shown" not in bad and "Per page" in bad  # 200 a page: all on one


# --- bulk actions on a full page -----------------------------------------------------------


def test_spellings_many_matches_one_by_one():
    from apps.uls.console import spellings, spellings_many

    many_problems(6)
    keys = list(
        License.objects.filter(callsign__startswith="K4X").values_list("raw_key", flat=True)
    )
    one_by_one = {}
    for k in keys:
        one_by_one.update(spellings(k))
    assert spellings_many(keys) == one_by_one and len(one_by_one) == 6


@pytest.mark.urls("spotter.urls_admin")
def test_a_full_page_takes_a_few_queries(admin_client, django_assert_max_num_queries,
                                         monkeypatch):  # fmt: skip
    from apps.uls import tasks

    sent = []
    monkeypatch.setattr(tasks.manual_lookup, "delay", lambda *a: sent.append(a))
    many_problems(120)
    keys = [str(k) for k in License.objects.filter(callsign__startswith="K4X")
            .values_list("raw_key", flat=True)]  # fmt: skip
    with django_assert_max_num_queries(40):  # not one or two per address
        admin_client.post("/config/uls/problems/bulk/", {
            "do": "lookup", "geocoder": "census", "keys": keys, "next": "/config/uls/problems/",
        })  # fmt: skip
    assert len(sent[0][0]) == 120 and sent[0][1] == "census"
    with django_assert_max_num_queries(40):
        admin_client.post("/config/uls/problems/bulk/", {"do": "pin", "keys": keys})
    admin_client.post("/config/uls/problems/pin/", {"keys": keys, "lat": "36", "lon": "-86"})
    assert (
        License.objects.filter(callsign__startswith="K4X", precision=Precision.PINNED).count()
        == 120
    )
