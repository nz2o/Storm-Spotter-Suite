"""FCC ULS files loaded by hand (apps.uls.upload): the pieces, the checks, the load, and the
FCC's 403 (owner request 2026-12-23)."""

import io
import zipfile
from datetime import timedelta

import pytest
import respx
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from apps.uls import config, fcc, jobs, load, upload
from apps.uls.models import License, Run
from tests.test_uls import ULS, am, base_file, en, hd, make_zip, on

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media(tmp_path, monkeypatch):
    monkeypatch.setattr(fcc, "PAUSE", 0)
    with override_settings(MEDIA_ROOT=tmp_path):
        yield tmp_path


def dated(data, when="Sun Dec 20 10:15:00 EST 2026"):
    """The zip with the FCC's counts line."""
    src = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out:
        for name in src.namelist():
            body = src.read(name)
            if name == "counts":
                body = f"File Creation Date: {when}\r\n  6 /x/HD.dat\r\n".encode()
            out.writestr(name, body)
    return buf.getvalue()


def gmrs_file():
    return make_zip(
        [hd(9, "WRAB123", service="ZA")],
        [en(9, "WRAB123", "FAM", "1 Oak St", "Nashville", "TN", "37201")],
        [],
    )


def send(data, name="l_amat.zip", service="amateur", kind="full", user=None):
    token = upload.start(name, len(data), service, kind == "full", user)
    for offset in range(0, len(data), 7):
        upload.add(token, offset, data[offset : offset + 7])
    return upload.finish(token)


# --- the pieces -----------------------------------------------------------------------------


def test_pieces_join_up_a_resent_one_is_ignored_and_a_gap_is_refused():
    data = dated(base_file())
    token = upload.start("l_amat.zip", len(data), "amateur", True, None)
    assert upload.add(token, 0, data[:100]) == 100
    assert upload.add(token, 0, data[:100]) == 100  # sent twice
    with pytest.raises(upload.UploadError, match="Expected the piece at 100"):
        upload.add(token, 200, data[200:300])
    with pytest.raises(upload.UploadError, match="Only 100"):
        upload.finish(token)
    upload.add(token, 100, data[100:])
    path, info = upload.finish(token)
    assert path.read_bytes() == data and info["service"] == "amateur" and info["full"]
    assert upload.meta(token) is None  # done with


@pytest.mark.parametrize(
    ("name", "size", "message"),
    [("notes.txt", 10, "zip"), ("l_amat.zip", 0, "empty"),
     ("l_amat.zip", fcc.MAX_BYTES + 1, "larger"), ("../../etc.zip", 10, "zip")],
)  # fmt: skip
def test_bad_names_and_sizes_are_refused_up_front(name, size, message):
    with pytest.raises(upload.UploadError, match=message):
        upload.start(name, size, "amateur", True, None)


def test_a_file_that_isnt_a_uls_zip_or_is_the_wrong_service_is_refused():
    with pytest.raises(upload.UploadError, match="isn't a ULS zip"):
        send(b"not a zip at all")
    with pytest.raises(upload.UploadError, match="isn't an amateur file. It looks like a GMRS"):
        send(gmrs_file(), name="l_gmrs.zip")
    assert not list(upload.folder().iterdir())  # refused files don't linger


def test_names_say_what_a_file_is():
    assert upload.guess("l_amat.zip") == ("amateur", True)
    assert upload.guess("/tmp/l_gmrs.zip") == ("gmrs", True)
    assert upload.guess("l_am_mon.zip") == ("amateur", False)
    assert upload.guess("L_GM_SUN.ZIP") == ("gmrs", False)
    assert upload.guess("other.zip") == (None, None)


def test_file_date_from_the_counts_line_or_the_newest_entry():
    archive = zipfile.ZipFile(io.BytesIO(dated(base_file(), "Tue Dec 22 08:00:21 EST 2026")))
    when = upload.file_date(archive)
    assert when.utcoffset() == timedelta(hours=-5) and (when.day, when.hour) == (22, 8)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("HD.dat", (2026, 12, 20, 9, 30, 0)), "")
    assert upload.file_date(zipfile.ZipFile(buf)).hour == 9


def test_abandoned_uploads_are_swept():
    token = upload.start("l_amat.zip", 10, "amateur", True, None)
    path = upload.folder() / f"{token}.zip.part"
    assert path.exists()
    assert upload.sweep() == 0
    assert upload.sweep(now=path.stat().st_mtime + upload.KEEP_SECONDS + 1) == 1
    assert not path.exists()


# --- loading ----------------------------------------------------------------------------------


def test_a_full_then_a_daily_file_load_and_move_the_state_on(admin_user):
    on()
    path, info = send(dated(base_file()))
    counts = jobs.load_file(path, "amateur", True, by=admin_user, name="l_amat.zip")
    assert counts["active"] == 4 and License.objects.filter(service="amateur").count() == 4
    run = Run.objects.get(kind="full")
    assert run.status == "ok" and run.source == "l_amat.zip (loaded by hand)"
    assert run.started_by == admin_user
    st = config.service_state("amateur")
    assert st["full_modified"].startswith("2026-12-20T10:15") and st["full_loaded_at"]

    daily = dated(make_zip([hd(7, "KD4NEW")],
                           [en(7, "KD4NEW", "NEW", "4 Pine St", "Nashville", "TN", "37201")],
                           [am(7, "KD4NEW", "T")]), "Tue Dec 22 08:00:21 EST 2026")  # fmt: skip
    path, _ = send(daily, name="l_am_mon.zip", kind="daily")
    jobs.load_file(path, "amateur", False)
    assert License.objects.filter(callsign="KD4NEW").exists()
    assert config.service_state("amateur")["daily_modified"].startswith("2026-12-22T08:00")

    # The same daily file again (or an older one) would undo later changes: refused.
    path, _ = send(daily, name="l_am_mon.zip", kind="daily")
    with pytest.raises(load.LoadError, match="no newer"):
        jobs.load_file(path, "amateur", False)
    assert Run.objects.filter(kind="daily", status="failed").count() == 1


def test_a_daily_file_before_any_full_file_is_refused():
    on()
    path, _ = send(dated(base_file()), name="l_am_mon.zip", kind="daily")
    with pytest.raises(load.LoadError, match="full file first"):
        jobs.load_file(path, "amateur", False)


def test_the_load_waits_for_a_running_job():
    on()
    path, _ = send(dated(base_file()))
    with jobs._Lock(), pytest.raises(jobs.Busy):
        jobs.load_file(path, "amateur", True)


def test_by_hand_the_hourly_job_doesnt_ask_the_fcc(monkeypatch):
    on(fetch="manual")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.head(f"{ULS}/complete/l_amat.zip").respond(200)
        jobs.tick()
    assert route.call_count == 0
    assert config.get()["fetch"] == "manual"


def test_the_lock_is_renewed_while_a_long_step_runs(monkeypatch):
    monkeypatch.setattr(jobs, "HEARTBEAT_SECONDS", 0.05)
    renewed = []
    monkeypatch.setattr(jobs._Lock, "renew", lambda self: renewed.append(1))
    import time

    with jobs._Lock():
        time.sleep(0.3)
    count = len(renewed)
    time.sleep(0.2)
    assert count >= 2 and len(renewed) == count  # and it stops with the lock


# --- the FCC's 403 ----------------------------------------------------------------------------


@respx.mock
def test_a_403_says_the_fcc_refuses_this_server_and_pauses():
    from apps.core import upstream

    on()
    head = respx.head(f"{ULS}/complete/l_amat.zip").respond(403)
    with pytest.raises(fcc.FccError, match="refusing this server's address"):
        jobs.run_now("full")
    assert upstream.pause_reason("data.fcc.gov") == "blocked"
    with pytest.raises(fcc.FccError, match="refusing this server's address.*Not asking again"):
        jobs.run_now("full")
    assert head.call_count == 1


# --- the console ------------------------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_console_upload_end_to_end(client, admin_user, monkeypatch):
    on()
    client.force_login(admin_user)
    page = client.get(reverse("console:uls"))
    assert b"Load a file by hand" in page.content and b"uls-upload.js" in page.content
    data = dated(base_file())
    r = client.post(reverse("console:uls-upload"),
                    {"name": "l_amat.zip", "size": len(data), "service": "amateur",
                     "kind": "full"})  # fmt: skip
    assert r.status_code == 200
    token, chunk = r.json()["token"], r.json()["chunk"]
    piece_url = reverse("console:uls-upload-piece", args=[token])
    r = client.post(piece_url, {"offset": "0", "piece": SimpleUploadedFile("piece", data[:50])})
    assert r.json() == {"have": 50}
    r = client.post(piece_url, {"offset": "80", "piece": SimpleUploadedFile("piece", b"x")})
    assert r.status_code == 409 and r.json()["have"] == 50
    too_big = SimpleUploadedFile("piece", b"x" * (chunk + 1))
    assert client.post(piece_url, {"offset": "50", "piece": too_big}).status_code == 400
    client.post(piece_url, {"offset": "50", "piece": SimpleUploadedFile("piece", data[50:])})
    r = client.post(reverse("console:uls-upload-done", args=[token]))
    assert r.status_code == 200 and r.json()["next"].endswith("#jobs")
    # Celery runs eagerly in tests: loaded, and the uploaded file is gone.
    assert License.objects.filter(service="amateur").count() == 4
    assert not list(upload.folder().iterdir())

    r = client.post(
        reverse("console:uls-upload"),
        {"name": "x.exe", "size": "5", "service": "amateur", "kind": "full"},
    )
    assert r.status_code == 400 and "zip" in r.json()["error"]


@pytest.mark.urls("spotter.urls_admin")
def test_console_saves_the_by_hand_choice(client, admin_user):
    on()
    client.force_login(admin_user)
    client.post(
        reverse("console:uls-save"),
        {"enabled": "on", "amateur": "on", "fetch": "manual", "geocoders": "census"},
    )
    assert config.get()["fetch"] == "manual"
    assert b"doesn't ask the FCC for files" in client.get(reverse("console:uls")).content


def test_uls_sync_file_command_loads_by_name(tmp_path):
    from django.core.management import call_command

    on()
    path = tmp_path / "l_amat.zip"
    path.write_bytes(dated(base_file()))
    call_command("uls_sync", "--file", str(path))
    assert Run.objects.get(kind="full").source == "l_amat.zip (loaded by hand)"
    assert config.service_state("amateur")["full_loaded_at"]
