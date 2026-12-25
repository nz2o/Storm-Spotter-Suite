"""Migrations at container start (spotter/automigrate.py, migrate_if_needed)."""

from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import connection

from spotter import automigrate

pytestmark = pytest.mark.django_db

ENTRYPOINT = Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh"


def run(*args):
    out = StringIO()
    call_command("migrate_if_needed", *args, stdout=out)
    return out.getvalue()


def test_nothing_pending_only_checks():
    # The test database is fully migrated, so this is the real check.
    assert automigrate.pending() == []
    assert "up to date" in run()


def test_pending_runs_the_deploy_steps(monkeypatch):
    plans = [["0027"], ["0027"], []]
    monkeypatch.setattr(automigrate, "pending", lambda: plans.pop(0))
    ran = []
    monkeypatch.setattr(
        "apps.core.management.commands.migrate_if_needed.call_command",
        lambda name, **k: ran.append(name),
    )
    out = run()
    assert "applying 1 migration" in out
    assert ran == ["migrate", "ensure_partitions", "sync_policies"]
    assert not _lock_held()


def test_another_container_got_there_first(monkeypatch):
    plans = [["0027"], []]
    monkeypatch.setattr(automigrate, "pending", lambda: plans.pop(0))
    ran = []
    monkeypatch.setattr(
        "apps.core.management.commands.migrate_if_needed.call_command",
        lambda name, **k: ran.append(name),
    )
    assert "already migrated" in run()
    assert ran == []
    assert not _lock_held()


def test_always_runs_even_when_up_to_date(monkeypatch):
    ran = []
    monkeypatch.setattr(
        "apps.core.management.commands.migrate_if_needed.call_command",
        lambda name, **k: ran.append(name),
    )
    run("--always")
    assert ran == ["migrate", "ensure_partitions", "sync_policies"]


def test_lock_released_when_a_step_fails(monkeypatch):
    monkeypatch.setattr(automigrate, "pending", lambda: ["0027"])

    def boom():
        raise RuntimeError("migration failed")

    with pytest.raises(RuntimeError):
        automigrate.run_if_needed(boom, lambda s: None)
    assert not _lock_held()


def _lock_held():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s",
            [automigrate.LOCK_KEY],
        )
        return cursor.fetchone()[0] > 0


def test_entrypoint_checks_before_each_long_running_role():
    text = ENTRYPOINT.read_text()
    for role in ("web | admin)", "worker)", "beat)", "nwws)"):
        block = text.split(f"  {role}\n", 1)[1].split(";;", 1)[0]
        assert "auto_migrate migrate_if_needed" in block, role
    for role in ("aprs-api)", "aprs-listen)"):
        block = text.split(f"  {role}\n", 1)[1].split(";;", 1)[0]
        assert "auto_migrate aprs_prepare --if-needed" in block, role
    assert "migrate_if_needed --always" in text
