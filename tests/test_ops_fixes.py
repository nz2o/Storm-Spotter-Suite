"""APRS-IS login callsign, the APRS layer's Measure only note, DisallowedHost logging."""

import logging

import pytest
from django.test import override_settings

from apps.aprsmon import limits


@pytest.mark.parametrize(("value", "login"), [("", ""), ("n0call", ""), ("NOCALL", ""),
                                              (" kd4sam ", "KD4SAM")])  # fmt: skip
def test_aprs_login_needs_a_real_callsign(monkeypatch, value, login):
    monkeypatch.setenv("APRS_IS_CALLSIGN", value)
    assert limits.login_callsign() == login


def test_disallowed_host_stays_out_of_the_status_error_log():
    logger = logging.getLogger("django.security.DisallowedHost")
    assert logger.propagate is False
    names = [type(h).__name__ for h in logger.handlers]
    assert "StreamHandler" in names and "RedisHandler" not in names


@pytest.mark.django_db
@override_settings(ALLOWED_HOSTS=["*"])
def test_measure_only_is_explained_under_the_aprs_layer(client, admin_user, monkeypatch):
    from apps.aprs import client as aprs_client
    from apps.aprs import config, views

    monkeypatch.setattr(views, "enabled", lambda user=None: True)
    monkeypatch.setattr(aprs_client, "get", lambda *a, **k: {"stations": []})
    monkeypatch.setattr(config, "get", lambda: {**config.DEFAULTS, "measure_only": True})
    client.force_login(admin_user)
    data = client.get("/map/aprs/").json()
    assert "Measure only is on" in data["note"]
    monkeypatch.setattr(config, "get", lambda: {**config.DEFAULTS, "measure_only": False})
    client.get("/map/aprs/?bbox=1,2,3,4")  # a new cache key
    assert "note" not in client.get("/map/aprs/?bbox=1,2,3,4").json()
