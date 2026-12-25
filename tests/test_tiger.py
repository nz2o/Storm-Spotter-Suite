"""The local TIGER geocoder, an optional component (owner request 2026-12-18)."""

import zipfile

import httpx
import pytest
import respx
from django.test import override_settings

from apps.uls import config, geocode, jobs, tiger, tiger_shim
from apps.uls.models import Geocode, License, Precision, Run

from .test_uls import CENSUS, base_file, load_bytes
from .test_uls import zips as zips  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
installed = override_settings(TIGER_ENABLED=True)


def fake_tiger(found_streets=("MAIN",), down=False):
    """A stand-in for tiger.geocode_batch: matches streets containing these words."""
    seen = []

    def batch(rows):
        if down:
            raise tiger.TigerError("The TIGER database went away")
        seen.extend(rows)
        found = {r[0]: (36.0, -86.0, "TIGER MATCH") for r in rows
                 if any(w in r[1].upper() for w in found_streets)}  # fmt: skip
        return found, {r[0] for r in rows}

    batch.seen = seen
    return batch


def census_reply(request):
    out = []
    for line in request.content.decode("latin-1").splitlines():
        if not line[:1].isdigit():
            continue
        ident = line.split(",")[0].strip('"')
        if "RADIO" in line:
            out.append(f'"{ident}","x","Match","Exact","CENSUS MATCH","-86.5,34.7","1","L"')
        else:
            out.append(f'"{ident}","x","No_Match"')
    return httpx.Response(200, text="\n".join(out))


# --- only when installed ---------------------------------------------------------------------


def test_tiger_choices_only_when_installed():
    assert "tiger,census" not in config.geocoder_choices()
    with installed:
        assert list(config.geocoder_choices())[:2] == ["tiger,census", "tiger"]
        config.save(enabled=True, geocoders="tiger,census")
        assert config.get()["geocoders"] == "tiger,census"
    # Uninstalled later: back to the default, Census.
    assert config.get()["geocoders"] == "census"


# --- geocoding --------------------------------------------------------------------------------


@installed
@respx.mock
def test_tiger_first_then_census_for_its_misses(zips, monkeypatch):  # noqa: F811
    config.save(enabled=True, states=["TN", "AL"], geocoders="tiger,census")
    load_bytes(base_file())
    batch = fake_tiger()
    monkeypatch.setattr(tiger, "geocode_batch", batch)
    route = respx.post(CENSUS).mock(side_effect=census_reply)
    counts, errors = geocode.run()
    assert not errors
    a = License.objects.get(callsign="K4AAA")  # 123 North Main Street
    assert (a.precision, a.geocode_source) == (Precision.ADDRESS, "tiger")
    club = License.objects.get(callsign="W4CLB")  # TIGER missed it: Census found it
    assert (club.precision, club.geocode_source) == (Precision.ADDRESS, "census")
    sent = route.calls[0].request.content.decode("latin-1")
    assert "MAIN" not in sent and "RADIO" in sent  # Census only got TIGER's misses
    assert counts["tiger_found"] == 1 and counts["census_found"] == 1
    assert Geocode.objects.get(provider="tiger").matched == "TIGER MATCH"


@installed
def test_tiger_only_misses_are_cached_and_down_waits(zips, monkeypatch):  # noqa: F811
    config.save(enabled=True, states=["TN"], geocoders="tiger")
    load_bytes(base_file())
    monkeypatch.setattr(tiger, "geocode_batch", fake_tiger(down=True))
    counts, errors = geocode.run()
    assert counts["errors"] == 1 and "went away" in errors[0]
    assert not Geocode.objects.exists()  # a failure isn't a miss
    assert License.objects.get(callsign="K4AAA").geocode_due is not None
    monkeypatch.setattr(tiger, "geocode_batch", fake_tiger())
    geocode.run()
    assert License.objects.get(callsign="K4AAA").geocode_source == "tiger"
    bravo = License.objects.get(callsign="K4BBB")  # TIGER's miss, with nothing after it
    assert bravo.precision == Precision.ZIP and Geocode.objects.filter(location=None).exists()


@installed
@respx.mock
def test_census_carries_on_when_tiger_is_down(zips, monkeypatch):  # noqa: F811
    config.save(enabled=True, states=["AL"], geocoders="tiger,census")
    load_bytes(base_file())
    monkeypatch.setattr(tiger, "geocode_batch", fake_tiger(down=True))
    respx.post(CENSUS).mock(side_effect=census_reply)
    counts, errors = geocode.run()
    assert errors and License.objects.get(callsign="W4CLB").geocode_source == "census"


# --- loading ----------------------------------------------------------------------------------


def test_loader_stand_ins(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    command = tiger_shim.load_command(["-s", "4269", "-g", "the_geom", "x.dbf", "t.de_faces"])
    assert command is None  # no such file: nothing to load
    (tmp_path / "x.dbf").write_bytes(b"")
    command = tiger_shim.load_command(["-D", "-a", "-s", "4269", "-g", "the_geom", "-W",
                                       "latin1", "x.dbf", "tiger_staging.DE_faces"])  # fmt: skip
    assert command[:5] == ["ogr2ogr", "-f", "PostgreSQL", "PG:", "x.dbf"]
    assert "tiger_staging.de_faces" in command and "-append" in command
    assert "GEOMETRY_NAME=the_geom" in command and "EPSG:4269" in command
    # A file already downloaded isn't fetched again (a stopped load resumes).
    path = tmp_path / "www2.census.gov/geo/tiger/X/a.zip"
    path.parent.mkdir(parents=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("a.dbf", "data")
    assert tiger_shim.get(["https://www2.census.gov/geo/tiger/X/a.zip", "--mirror"]) == 0
    assert tiger_shim.unzip(["-o", "-d", str(tmp_path / "out"), str(path)]) == 0
    assert (tmp_path / "out/a.dbf").read_text() == "data"
    assert tiger_shim.unzip(["-o", "-d", "out", "tl_*_faces.zip"]) == 0  # an unmatched glob


@pytest.fixture
def tiger_db(settings):
    settings.TIGER_ENABLED = True
    settings.TIGER_DB_NAME = "sss_test_tiger"
    yield settings.TIGER_DB_NAME
    with tiger.connect("postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS sss_test_tiger WITH (FORCE)")


def test_prepare_sets_up_the_database_and_loader(tiger_db):
    tiger.prepare()
    tiger.prepare()  # safe to run again (every deploy)
    with tiger.connect() as conn:
        script = conn.execute("SELECT loader_generate_nation_script('sss')").fetchone()[0]
        skipped = conn.execute(
            "SELECT array_agg(lookup_name ORDER BY lookup_name) FROM tiger.loader_lookuptables"
            " WHERE NOT load"
        ).fetchone()[0]
    assert "sss_get https://www2.census.gov/geo/tiger/" in script
    assert str(tiger.SHIM) in script and "SHP2PGSQL=sss_load" in script
    assert {"tract", "tabblock20", "bg"} <= set(skipped)
    assert tiger.status()["ok"] and tiger.year() >= 2024


def test_geocoder_functions_found_without_a_schema_name(tiger_db):
    """The geocoder's own package (PostgreSQL 19 + PostGIS 3.7) doesn't put its schema on the
    search path the way PostGIS 3.6's bundled one did; the app and the loader's SQL call its
    functions by bare name, on our connections and on plain ones (the loader shim's)."""
    import psycopg

    tiger.prepare()
    with tiger.connect() as conn:
        assert "tiger" in conn.execute("SHOW search_path").fetchone()[0]
        assert conn.execute("SELECT pprint_addy(normalize_address('1 Main St, Dover, DE'))"
                            ).fetchone()[0].startswith("1 Main St")  # fmt: skip
    params = tiger._params(None)
    with psycopg.connect(**params) as conn:  # no options: the database's own setting
        assert "tiger" in conn.execute("SHOW search_path").fetchone()[0]


def test_load_job_records_and_retries_zip_placements(zips, monkeypatch, settings):  # noqa: F811
    settings.TIGER_ENABLED = True
    config.save(enabled=True, states=["TN"], geocoders="tiger,census")
    load_bytes(base_file())
    License.objects.filter(callsign="K4BBB").update(precision=Precision.ZIP,
                                                    geocode_source="not_found",
                                                    geocode_due=None)  # fmt: skip
    calls = []
    monkeypatch.setattr(tiger, "load", lambda states, **kw: calls.append(states)
                        or {"loaded": ["TN"], "skipped": [], "stopped": False})  # fmt: skip
    out = jobs.load_tiger()
    assert calls == [["TN"]] and out["loaded"] == ["TN"]
    run = Run.objects.get(kind=Run.Kind.TIGER)
    assert run.status == Run.Status.OK and "TN" in run.source
    assert License.objects.get(callsign="K4BBB").geocode_due is not None  # asked again


@pytest.mark.urls("spotter.urls_admin")
def test_config_panel_and_load_button(admin_client, monkeypatch, settings):
    page = admin_client.get("/config/uls/").content.decode()
    assert "Local TIGER geocoder" not in page
    assert admin_client.post("/config/uls/run/", {"kind": "tiger"}).status_code == 404
    settings.TIGER_ENABLED = True
    monkeypatch.setattr(tiger, "status", lambda: {"installed": True, "ok": True, "error": "",
                        "year": 2025, "states": {}, "nation": None, "size": None})  # fmt: skip
    config.save(enabled=True, states=["TN"])
    page = admin_client.get("/config/uls/").content.decode()
    assert "Local TIGER geocoder" in page and "Load TN" in page
    assert "Local TIGER geocoder, then US Census" in page  # the geocoder choice
    queued = []
    from apps.uls import tasks

    monkeypatch.setattr(tasks.load_tiger, "delay", lambda *a: queued.append(a))
    response = admin_client.post("/config/uls/run/", {"kind": "tiger"})
    assert response.status_code == 302 and queued
