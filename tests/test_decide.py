from datetime import UTC, datetime, timedelta

import pytest

from apps.slack.decide import Action, AlertRelayContext, decide

T0 = datetime(2026, 11, 29, 18, 0, tzinfo=UTC)


def ctx(**overrides):
    base = {
        "stream_enabled": True,
        "event_type_allowed": True,
        "baseline_at": None,
        "alert_status": "active",
        "version_sent_at": T0,
        "content_sha256": "b",
        "posted_before": False,
        "last_posted_action": None,
        "last_posted_sha256": None,
    }
    base.update(overrides)
    return AlertRelayContext(**base)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, Action.NEW),
        ({"stream_enabled": False}, Action.SKIP),
        ({"event_type_allowed": False}, Action.SKIP),
        # Baseline: active before the stream started -> silent; changed after -> NEW.
        ({"baseline_at": T0}, Action.SKIP),
        ({"baseline_at": T0 - timedelta(minutes=1)}, Action.NEW),
        ({"baseline_at": T0, "force": True}, Action.MANUAL),
        # Never announce the end of something never announced.
        ({"alert_status": "cancelled"}, Action.SKIP),
        ({"expiring": True}, Action.SKIP),
        # Posted before.
        (
            {"posted_before": True, "last_posted_action": "new", "last_posted_sha256": "b"},
            Action.SKIP,
        ),
        (
            {"posted_before": True, "last_posted_action": "new", "last_posted_sha256": "a"},
            Action.UPDATED,
        ),
        (
            {"posted_before": True, "last_posted_action": "new", "alert_status": "cancelled"},
            Action.CANCELLED,
        ),
        (
            {"posted_before": True, "last_posted_action": "updated", "expiring": True},
            Action.EXPIRED,
        ),
        (
            {"posted_before": True, "last_posted_action": "new", "alert_status": "expired"},
            Action.EXPIRED,
        ),
        (
            {"posted_before": True, "last_posted_action": "cancelled", "alert_status": "cancelled"},
            Action.SKIP,
        ),
        ({"posted_before": True, "last_posted_action": "new", "force": True}, Action.SKIP),
    ],
)
def test_decision_table(overrides, expected):
    assert decide(ctx(**overrides)) == expected
