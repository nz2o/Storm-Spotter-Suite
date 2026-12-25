"""One live tracker per account (owner request 2026-12-25): a second browser with the map
open (a computer while the phone tracks) doesn't send its own position over the phone's."""

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts import presence
from apps.accounts.models import UserPresence

from .test_nets import person

pytestmark = pytest.mark.django_db
PHONE, COMPUTER = "phone-id", "computer-id"


def at(minutes):
    return timezone.now() + timedelta(minutes=minutes)


def where(user):
    p = UserPresence.objects.get(user=user)
    return round(p.location.y, 2), round(p.location.x, 2)


@pytest.fixture
def sam():
    user = person("sam", "KD4SAM")
    presence.update(user, status="mobile", device=PHONE, claim=True, now=at(0))
    presence.update(user, lat=33.5, lon=-86.8, device=PHONE, now=at(0))
    return user


def test_the_other_browser_is_ignored_and_told(sam):
    r = presence.update(sam, lat=40.0, lon=-100.0, device=COMPUTER, now=at(2))
    assert r["trackerElsewhere"] and r["tracking"]
    assert where(sam) == (33.5, -86.8)
    assert not presence.update(sam, lat=33.6, lon=-86.8, device=PHONE, now=at(2))[
        "trackerElsewhere"
    ]
    assert where(sam) == (33.6, -86.8)


def test_starting_on_the_other_browser_takes_over(sam):
    r = presence.update(sam, tracking=True, device=COMPUTER, claim=True, now=at(2))
    assert not r["trackerElsewhere"]
    presence.update(sam, lat=40.0, lon=-100.0, device=COMPUTER, now=at(2))
    assert where(sam) == (40.0, -100.0)
    r = presence.update(sam, lat=33.6, lon=-86.8, device=PHONE, now=at(4))
    assert r["trackerElsewhere"] and where(sam) == (40.0, -100.0)  # the phone stands down


def test_a_status_check_never_takes_over():
    user = person("pat", "KD4PAT")
    presence.update(user, status="mobile", now=at(0))  # tracking from before device ids
    presence.update(user, device=COMPUTER, now=at(0))  # the computer only checks in
    presence.update(user, lat=33.5, lon=-86.8, device=PHONE, now=at(1))
    assert where(user) == (33.5, -86.8)  # the phone, sending, became the tracker
    r = presence.update(user, lat=40.0, lon=-100.0, device=COMPUTER, now=at(2))
    assert r["trackerElsewhere"] and where(user) == (33.5, -86.8)


def test_a_silent_tracker_gives_way(sam):
    r = presence.update(sam, lat=40.0, lon=-100.0, device=COMPUTER, now=at(11))
    assert not r["trackerElsewhere"] and where(sam) == (40.0, -100.0)


def test_stopping_clears_the_tracker_and_old_pages_work_as_before(sam):
    presence.update(sam, tracking=False, device=COMPUTER, now=at(1))
    presence.update(sam, tracking=True, now=at(2))
    r = presence.update(sam, lat=40.0, lon=-100.0, device=COMPUTER, now=at(3))
    assert not r["trackerElsewhere"] and where(sam) == (40.0, -100.0)
    r = presence.update(sam, lat=41.0, lon=-100.0, now=at(5))  # no device id: as before
    assert not r["trackerElsewhere"] and where(sam) == (41.0, -100.0)


def test_the_presence_endpoint_passes_device_and_claim(client, sam):
    client.force_login(sam)
    post = lambda **d: client.post(  # noqa: E731
        "/accounts/presence/", json.dumps(d), content_type="application/json"
    ).json()
    assert post(lat=40.0, lon=-100.0, device=COMPUTER)["trackerElsewhere"]
    assert not post(tracking=True, device=COMPUTER, claim=True)["trackerElsewhere"]
    assert post(device=PHONE)["trackerElsewhere"]
