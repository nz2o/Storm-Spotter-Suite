"""Archive-then-drop retention on the partitioned log tables."""

from datetime import UTC, datetime

import pytest
from django.db import connection, transaction
from django.db.utils import DatabaseError

from apps.accounts.models import LoginEvent, User
from apps.core.models import RetentionPolicy
from apps.core.partitions import add_months, ensure_monthly_partitions
from apps.core.retention import run_retention

pytestmark = pytest.mark.django_db

# "Now" for these tests is mid-June 2030; data spans back to 2026.
NOW = datetime(2030, 6, 15, tzinfo=UTC)


def location_of(table, row_id):
    with connection.cursor() as cursor:
        for candidate in (table, f"{table}_archive"):
            cursor.execute(
                f"SELECT tableoid::regclass::text FROM {candidate} WHERE id = %s",  # noqa: S608
                [row_id],
            )
            row = cursor.fetchone()
            if row:
                return row[0]
    return None


@pytest.fixture
def history():
    """Monthly partitions Jan 2027 .. Jul 2030 with one login event in each."""
    user = User.objects.create_user("ret")
    ids = {}
    start = datetime(2027, 1, 1, tzinfo=UTC)
    for offset in range(43):
        month = add_months(start, offset)
        ensure_monthly_partitions(months_ahead=0, now=month)
        event = LoginEvent.objects.create(
            occurred_at=month.replace(day=10), user=user, event_type="login", auth_method="password"
        )
        ids[f"{month:%Y%m}"] = event.id
    return ids


def test_archives_after_12_months_and_drops_after_24_more(history):
    policy = RetentionPolicy.objects.get(table_name="accounts_login_event")
    run_retention(now=NOW, policies=[policy])

    # Live: months that ended less than 12 months before June 2030 (Jun 2029 onward).
    assert location_of("accounts_login_event", history["202906"]) == "accounts_login_event_p202906"
    # Archived: ended 12+ months ago but less than 36 (Jun 2027 .. May 2029).
    assert (
        location_of("accounts_login_event", history["202905"])
        == "accounts_login_event_archive_p202905"
    )
    assert (
        location_of("accounts_login_event", history["202706"])
        == "accounts_login_event_archive_p202706"
    )
    # Dropped: ended 36+ months ago (May 2027 and earlier).
    assert location_of("accounts_login_event", history["202705"]) is None
    assert location_of("accounts_login_event", history["202701"]) is None

    policy.refresh_from_db()
    assert policy.last_run_at == NOW
    assert policy.last_error == ""
    assert "archived" in policy.last_result


def test_is_idempotent(history):
    policy = RetentionPolicy.objects.get(table_name="accounts_login_event")
    run_retention(now=NOW, policies=[policy])
    second = run_retention(now=NOW, policies=[policy])["accounts_login_event"]
    assert second.archived == [] and second.dropped == []


def test_archived_month_no_longer_accepts_live_inserts(history):
    run_retention(
        now=NOW, policies=[RetentionPolicy.objects.get(table_name="accounts_login_event")]
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        LoginEvent.objects.create(
            occurred_at=datetime(2028, 3, 3, tzinfo=UTC), event_type="login", auth_method="x"
        )


def test_settings_are_honoured(history):
    policy = RetentionPolicy.objects.get(table_name="accounts_login_event")
    policy.archive_after_months, policy.archive_keep_months = 6, 6
    policy.save()
    run_retention(now=NOW, policies=[policy])
    table = "accounts_login_event"
    assert location_of(table, history["202912"]) == "accounts_login_event_p202912"
    assert location_of(table, history["202911"]) == "accounts_login_event_archive_p202911"
    assert location_of(table, history["202906"]) == "accounts_login_event_archive_p202906"
    assert location_of(table, history["202905"]) is None


def test_disabled_policies_are_skipped(history):
    RetentionPolicy.objects.update(is_enabled=False)
    assert run_retention(now=NOW) == {}
    assert location_of("accounts_login_event", history["202701"]) == "accounts_login_event_p202701"


@pytest.mark.urls("spotter.urls_admin")
def test_admin_panel_edits_policy_and_runs_now(admin_client, history):
    listing = admin_client.get("/core/retentionpolicy/")
    assert listing.status_code == 200
    assert b"Login events" in listing.content and b"Slack relay log" in listing.content

    response = admin_client.post(
        "/core/retentionpolicy/accounts_login_event/change/",
        {"is_enabled": "on", "archive_after_months": "18", "archive_keep_months": "30"},
    )
    assert response.status_code == 302
    policy = RetentionPolicy.objects.get(table_name="accounts_login_event")
    assert (policy.archive_after_months, policy.archive_keep_months) == (18, 30)
    assert policy.modified_by.is_superuser

    response = admin_client.post(
        "/core/retentionpolicy/",
        {"action": "run_now", "index": 0, "_selected_action": ["accounts_login_event"]},
        follow=True,
    )
    assert response.status_code == 200
    assert b"Login events: archived" in response.content
