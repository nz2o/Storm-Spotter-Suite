"""Config → CWAs: removing an office (owner request 2026-12-04)."""

import pytest

from apps.alerts.models import Alert, Office
from apps.core import mapdata
from apps.slack import relay

pytestmark = [pytest.mark.django_db, pytest.mark.urls("spotter.urls_admin")]


def office(code, selected=True, primary=False):
    return Office.objects.create(
        code=code, name=f"NWS {code}", states=["AL"], is_selected=selected, is_primary=primary
    )


def active_alert(o):
    from .test_live_map import make_alert

    alert = make_alert("Tornado Warning", f"KEY-{o.code}")
    Alert.objects.filter(pk=alert.pk).update(office=o)
    return alert


def test_unused_office_is_deleted(admin_client):
    office("BMX", primary=True)
    office("HUN")
    page = admin_client.post("/config/cwas/HUN/remove/").content.decode()
    assert "HUN removed" in page
    assert not Office.objects.filter(code="HUN").exists()


def test_office_with_history_is_unlisted_and_its_alerts_leave(admin_client):
    bmx = office("BMX", primary=True)
    hun = office("HUN")
    alert = active_alert(bmx)
    assert alert in mapdata.active_alerts()
    page = admin_client.post("/config/cwas/BMX/remove/").content.decode()
    assert "removed from the list" in page and "Primary is now HUN" in page
    bmx.refresh_from_db()
    hun.refresh_from_db()
    assert (bmx.is_listed, bmx.is_selected, bmx.is_primary) == (False, False, False)
    assert hun.is_primary
    assert alert not in mapdata.active_alerts()
    assert '"mono">BMX' not in admin_client.get("/config/cwas/").content.decode()
    assert relay.relay_alert(alert.pk) == "skip"


def test_re_adding_relists(admin_client, monkeypatch):
    from apps.alerts import offices

    bmx = office("BMX", selected=False)
    Office.objects.filter(pk=bmx.pk).update(is_listed=False)

    class Client:
        def get_json(self, path, *a, **k):
            return {"name": "Birmingham", "counties": []}

    offices.add_office("BMX", Client())
    bmx.refresh_from_db()
    assert bmx.is_listed and not bmx.is_selected
