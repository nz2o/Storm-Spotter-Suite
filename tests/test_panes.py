"""Resizable panels with minimize / restore on the home page and net control (panes.js)."""

import pytest

from .test_reports import spotter  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def test_home_panels_are_marked_for_panes(client, spotter):  # noqa: F811
    client.force_login(spotter)
    body = client.get("/").content.decode()
    for name in ("left", "map", "layers", "right", "bottom"):
        assert f'data-pane="{name}"' in body
    assert "js/panes" in body


def test_net_panels_are_marked_for_panes(client, spotter):  # noqa: F811
    from django.contrib.auth.models import Group

    from apps.alerts.models import Office
    from apps.nets import service

    from .test_nets import SQUARE

    spotter.groups.add(Group.objects.get(name="net_control"))
    office = Office.objects.create(
        code="BMX", name="Birmingham", boundary=SQUARE, is_selected=True, is_primary=True
    )
    net = service.activate(spotter, "Test net", [office])
    client.force_login(spotter)
    body = client.get(f"/net/{net.pk}/").content.decode()
    for name in ("stations", "map", "layers", "queue", "tasks", "log"):
        assert f'data-pane="{name}"' in body
    assert "js/panes" in body
