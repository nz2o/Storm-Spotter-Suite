"""Schema-level behaviour: partitions, constraints, and seed data."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.contrib.gis.geos import Point
from django.db import IntegrityError, connection, transaction

from apps.accounts.models import LoginEvent, User, UserPhone
from apps.alerts.models import Office
from apps.core.partitions import PARTITIONED_TABLES, ensure_monthly_partitions
from apps.reports.models import HazardType, SpotterReport
from apps.slack.models import RelayStream, SlackConfig

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def violates(fn):
    with pytest.raises(IntegrityError), transaction.atomic():
        fn()


# --- partitions -------------------------------------------------------------------------


def test_ensure_partitions_creates_current_and_future_months_idempotently():
    first = ensure_monthly_partitions(months_ahead=2, now=NOW)
    assert len(first.created) == 3 * len(PARTITIONED_TABLES)
    assert "alerts_alert_version_p202611" in first.created
    assert "slack_post_p202701" in first.created  # crosses the year boundary
    again = ensure_monthly_partitions(months_ahead=2, now=NOW)
    assert again.created == []


def test_rows_land_in_their_monthly_partition():
    ensure_monthly_partitions(months_ahead=0, now=NOW)
    event = LoginEvent.objects.create(occurred_at=NOW, event_type="login", auth_method="password")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tableoid::regclass::text FROM accounts_login_event WHERE id = %s", [event.id]
        )
        assert cursor.fetchone()[0] == "accounts_login_event_p202611"


def test_rows_outside_monthly_partitions_fall_back_to_default():
    event = LoginEvent.objects.create(
        occurred_at=datetime(2001, 1, 1, tzinfo=UTC), event_type="logout", auth_method="password"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tableoid::regclass::text FROM accounts_login_event WHERE id = %s", [event.id]
        )
        assert cursor.fetchone()[0] == "accounts_login_event_default"


def test_login_event_type_is_checked():
    violates(lambda: LoginEvent.objects.create(occurred_at=NOW, event_type="nope", auth_method="x"))


# --- accounts constraints ---------------------------------------------------------------


def test_callsign_unique_case_insensitive_and_formatted():
    User.objects.create_user("a", callsign="KN4ABC")
    violates(lambda: User.objects.create_user("b", callsign="KN4ABC"))
    violates(lambda: User.objects.create_user("c", callsign="kn4 abc"))


def test_phone_must_be_e164_and_one_primary():
    user = User.objects.create_user("p")
    violates(lambda: UserPhone.objects.create(user=user, number="205-555-1234"))
    UserPhone.objects.create(user=user, number="+12055551234", is_primary=True)
    violates(lambda: UserPhone.objects.create(user=user, number="+12055559999", is_primary=True))


# --- alerts constraints -----------------------------------------------------------------


def test_only_one_primary_office_and_it_must_be_selected():
    Office.objects.create(code="BMX", name="Birmingham", is_selected=True, is_primary=True)
    violates(
        lambda: Office.objects.create(
            code="HUN", name="Huntsville", is_selected=True, is_primary=True
        )
    )
    violates(lambda: Office.objects.create(code="FFC", name="Peachtree City", is_primary=True))


# --- reports constraints ----------------------------------------------------------------


def make_report(**overrides):
    fields = {
        "hazard_id": "hail",
        "magnitude": Decimal("1.00"),
        "observed_at": NOW,
        "location": Point(-86.8, 33.5, srid=4326),
        "location_source": "device",
        "moderation_status": "pending",
    }
    fields.update(overrides)
    return SpotterReport.objects.create(**fields)


def test_anonymous_report_must_go_through_moderation():
    make_report()  # anonymous + pending: fine
    violates(lambda: make_report(moderation_status="published"))


def test_registered_report_publishes_directly():
    user = User.objects.create_user("spotter")
    make_report(submitted_by=user, moderation_status="published")
    violates(lambda: make_report(submitted_by=user, moderation_status="pending"))


def test_client_submission_id_deduplicates_retries():
    import uuid

    submission = uuid.uuid4()
    make_report(client_submission_id=submission)
    violates(lambda: make_report(client_submission_id=submission))


# --- slack constraints ------------------------------------------------------------------


def insert_post(action, alert_id=None):
    stream_id = RelayStream.objects.get(code="alerts").id
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO slack_post (posted_at, stream_id, delivery_method, action, alert_id,"
            " succeeded) VALUES (%s, %s, 'bot', %s, %s, true)",
            [NOW, stream_id, action, alert_id],
        )


def test_slack_post_needs_exactly_one_subject_except_tests():
    insert_post("test")
    violates(lambda: insert_post("new"))


# --- seed data --------------------------------------------------------------------------


def test_seed_data_present():
    assert set(Group.objects.values_list("name", flat=True)) >= {
        "administrator",
        "moderator",
        "standard",
    }
    assert list(HazardType.objects.values_list("code", flat=True)) == [
        "hail",
        "wind_damage",
        "flooding",
        "tornado_funnel",
    ]
    assert SlackConfig.objects.get().delivery_method == "bot"
    assert set(RelayStream.objects.values_list("code", flat=True)) == {"alerts", "lsr", "spotter"}
    assert not RelayStream.objects.filter(is_enabled=True).exists()
