"""Schema-level behaviour: partitions, constraints, and seed data."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.contrib.gis.geos import Point
from django.db import IntegrityError, connection, transaction
from django.db.utils import DatabaseError

from apps.accounts.models import LoginEvent, User, UserOffice, UserPhone
from apps.alerts.models import LocalStormReport, Office, TextProduct
from apps.core.models import RetentionPolicy
from apps.core.partitions import PARTITIONED_TABLES, ensure_monthly_partitions
from apps.reports.models import HazardType, SpotterReport
from apps.slack.models import RelayStream, SlackConfig

pytestmark = pytest.mark.django_db

NOW = datetime.now(UTC)
FAR_FUTURE = datetime(2031, 11, 15, tzinfo=UTC)


def violates(fn, exc=IntegrityError):
    with pytest.raises(exc), transaction.atomic():
        fn()


def partition_of(table, row_id):
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT tableoid::regclass::text FROM {table} WHERE id = %s", [row_id])  # noqa: S608
        return cursor.fetchone()[0]


# --- partitions -------------------------------------------------------------------------


def test_ensure_partitions_creates_current_and_future_months_idempotently():
    first = ensure_monthly_partitions(months_ahead=2, now=FAR_FUTURE)
    assert len(first.created) == 3 * len(PARTITIONED_TABLES)
    assert "slack_post_p203111" in first.created
    assert "accounts_login_event_p203201" in first.created  # crosses the year boundary
    assert ensure_monthly_partitions(months_ahead=2, now=FAR_FUTURE).created == []


def test_rows_land_in_their_monthly_partition():
    event = LoginEvent.objects.create(occurred_at=NOW, event_type="login", auth_method="password")
    assert partition_of("accounts_login_event", event.id) == f"accounts_login_event_p{NOW:%Y%m}"


def test_no_default_partition_so_out_of_range_inserts_fail():
    violates(
        lambda: LoginEvent.objects.create(
            occurred_at=datetime(2001, 1, 1, tzinfo=UTC), event_type="logout", auth_method="x"
        ),
        exc=DatabaseError,
    )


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


def test_user_can_belong_to_several_offices_with_one_primary():
    user = User.objects.create_user("multi")
    bmx = Office.objects.create(code="BMX", name="Birmingham")
    hun = Office.objects.create(code="HUN", name="Huntsville")
    ffc = Office.objects.create(code="FFC", name="Peachtree City")
    UserOffice.objects.create(user=user, office=bmx, is_primary=True)
    UserOffice.objects.create(user=user, office=hun)
    assert set(user.offices.values_list("code", flat=True)) == {"BMX", "HUN"}
    violates(lambda: UserOffice.objects.create(user=user, office=ffc, is_primary=True))
    violates(lambda: UserOffice.objects.create(user=user, office=hun))


# --- alerts constraints -----------------------------------------------------------------


def test_only_one_primary_office_and_it_must_be_selected():
    Office.objects.create(code="BMX", name="Birmingham", is_selected=True, is_primary=True)
    violates(
        lambda: Office.objects.create(
            code="HUN", name="Huntsville", is_selected=True, is_primary=True
        )
    )
    violates(lambda: Office.objects.create(code="FFC", name="Peachtree City", is_primary=True))


def test_lsr_revision_and_corrected_at_must_agree():
    office = Office.objects.create(code="BMX", name="Birmingham")
    product = TextProduct.objects.create(
        product_id="p1",
        product_type="LSR",
        office=office,
        issued_at=NOW,
        product_text="...",
        received_at=NOW,
    )

    def lsr(key, **extra):
        return LocalStormReport.objects.create(
            text_product=product,
            first_text_product=product,
            office=office,
            event_at=NOW,
            event_type="HAIL",
            location="2 N PELHAM",
            geom=Point(-86.8, 33.3, srid=4326),
            report_key=key,
            received_at=NOW,
            **extra,
        )

    lsr("a")
    lsr("b", revision=2, corrected_at=NOW)
    violates(lambda: lsr("c", revision=2))
    violates(lambda: lsr("d", corrected_at=NOW))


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
    make_report()
    violates(lambda: make_report(moderation_status="published"))


def test_registered_report_publishes_directly():
    user = User.objects.create_user("spotter")
    make_report(submitted_by=user, moderation_status="published")
    violates(lambda: make_report(submitted_by=user, moderation_status="pending"))


def test_client_submission_id_deduplicates_retries():
    submission = uuid.uuid4()
    make_report(client_submission_id=submission)
    violates(lambda: make_report(client_submission_id=submission))


# --- slack constraints ------------------------------------------------------------------


def insert_post(action, alert_id=None, posted_at=None):
    stream_id = RelayStream.objects.get(code="alerts").id
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO slack_post (posted_at, stream_id, delivery_method, action, alert_id,"
            " succeeded) VALUES (%s, %s, 'bot', %s, %s, true) RETURNING id",
            [posted_at or NOW, stream_id, action, alert_id],
        )
        return cursor.fetchone()[0]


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
        "non_severe",
        "misc",
    ]
    assert SlackConfig.objects.get().delivery_method == "bot"
    assert set(RelayStream.objects.values_list("code", flat=True)) == {
        "alerts",
        "lsr",
        "spotter",
        "spc",
    }
    assert not RelayStream.objects.filter(is_enabled=True).exists()
    policies = {p.table_name: p for p in RetentionPolicy.objects.all()}
    assert set(policies) == {t for t, _ in PARTITIONED_TABLES}
    assert all(
        p.archive_after_months == 12 and p.archive_keep_months == 24 for p in policies.values()
    )
