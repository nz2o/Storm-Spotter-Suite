"""A net's key points: ICS posts, staging areas and other sites (FR-17; owner request
2026-12-16)."""

import json

import pytest

from apps.accounts import places
from apps.nets import keypoints, service
from apps.nets.models import KeyPoint, LogEntry

from .test_net_views import ncs, net  # noqa: F401  (fixtures)
from .test_nets import office, person  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db

AREA = {"type": "Polygon", "coordinates": [[[-86.9, 33.4], [-86.8, 33.4], [-86.8, 33.5],
                                             [-86.9, 33.5]]]}  # fmt: skip


def act(client, net, action, **data):  # noqa: F811
    return client.post(f"/net/{net.pk}/act/{action}/", data, HTTP_HX_REQUEST="true")


def lines(net):  # noqa: F811
    return list(net.log.filter(kind="key_point").order_by("id").values_list("text", flat=True))


def test_set_by_address_pin_or_area(net, ncs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(places, "lookup", lambda address: (33.3, -86.8))
    icp = keypoints.save(net, ncs, "icp", address="100 Main St, Pelham AL")
    assert icp.name == "Incident Command Post" and icp.geom.geom_type == "Point"
    stage = keypoints.save(net, ncs, "staging", name="Staging A", lat="33.35", lon="-86.75",
                           notes="Ch 2")  # fmt: skip
    zone = keypoints.save(net, ncs, "staging", name="Staging B", area=json.dumps(AREA))
    assert zone.is_area and stage.notes == "Ch 2"
    assert lines(net) == [
        "Incident Command Post “Incident Command Post” set",
        "Staging Area “Staging A” set: Ch 2",
        "Staging Area “Staging B” set (an area)",
    ]
    entry = net.log.filter(kind="key_point").order_by("id").first()
    assert entry.location is not None and entry.location_text == "100 Main St, Pelham AL"
    with pytest.raises(service.NetError, match="Put it on the map"):
        keypoints.save(net, ncs, "base")
    with pytest.raises(service.NetError, match="kind of place"):
        keypoints.save(net, ncs, "bunker", lat="33", lon="-86")
    bowtie = {"type": "Polygon", "coordinates": [[[-87, 33], [-86, 34], [-86, 33], [-87, 34]]]}
    with pytest.raises(service.NetError, match="cross"):
        keypoints.save(net, ncs, "camp", area=json.dumps(bowtie))


def test_move_change_and_remove(net, ncs):  # noqa: F811
    point = keypoints.save(net, ncs, "staging", name="Staging A", lat="33.35", lon="-86.75")
    keypoints.save(net, ncs, "staging", name="Staging A", lat="33.40", lon="-86.70",
                   point_id=point.pk)  # fmt: skip
    point.refresh_from_db()
    assert round(point.geom.y, 2) == 33.40
    keypoints.save(net, ncs, "base", name="Base 1", point_id=point.pk)  # no new spot: kept
    point.refresh_from_db()
    assert point.kind == "base" and round(point.geom.y, 2) == 33.40
    keypoints.remove(net, ncs, point.pk)
    assert not keypoints.active(net).exists() and KeyPoint.objects.get().removed_at  # kept
    assert lines(net)[1:] == ["Staging Area “Staging A” moved", "Base “Base 1” changed",
                              "Base “Base 1” removed"]  # fmt: skip
    with pytest.raises(service.NetError):
        keypoints.remove(net, ncs, point.pk)


def test_net_control_only_and_on_the_map(client, net, ncs):  # noqa: F811
    client.force_login(person("sam", "KD4SAM"))
    r = act(client, net, "key_point", kp_kind="icp", lat="33.3", lon="-86.8")
    assert r.status_code == 403
    client.force_login(ncs)
    r = act(client, net, "key_point", kp_kind="icp", name="ICP", lat="33.3", lon="-86.8")
    assert r["X-Net-Result"] == "ok" and "net-keypoints" in r.content.decode()
    act(client, net, "key_point", kp_kind="staging", name="Staging B", area=json.dumps(AREA))
    data = client.get(f"/net/{net.pk}/map/").json()["keyPoints"]["features"]
    assert {f["properties"]["name"]: f["geometry"]["type"] for f in data} == {
        "ICP": "Point", "Staging B": "Polygon"}  # fmt: skip
    assert data[0]["properties"]["badge"] in ("ICP", "S")
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "data-key-form" in page and "Staging B" in page and 'data-net-layer="keypoints"' in page
    point = KeyPoint.objects.get(name="ICP")
    act(client, net, "key_point_remove", point=point.pk)
    assert not keypoints.active(net).filter(pk=point.pk).exists()
    assert LogEntry.objects.filter(net=net, kind="key_point").count() == 3


def test_not_on_a_secured_net(net, ncs):  # noqa: F811
    service.secure(net, ncs)
    with pytest.raises(service.NetError):
        keypoints.save(net, ncs, "icp", lat="33.3", lon="-86.8")
