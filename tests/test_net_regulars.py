"""Regulars on the net control screen (owner request 2026-12-27), and the Portable and
Short time check-in types."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.utils import timezone

from apps.nets import regulars, service
from apps.nets.models import Net, Station
from apps.nets.service import parse_check_ins

from .test_nets import office, person  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_geocode(monkeypatch):
    from apps.nets import tasks

    monkeypatch.setattr(tasks.locate_station, "delay", lambda pk: None)


@pytest.fixture
def ncs(office):  # noqa: F811
    return person("ncs", "K4NCS", role=True)


def run(ncs, offices, callsigns, name="Tuesday net", days_ago=7, **kw):
    """A past net with these check-ins ({callsign: kind})."""
    net = service.activate(ncs, name, offices, **kw)
    for call, kind in callsigns.items():
        service.check_in(net, ncs, call, kind)
    service.secure(net, ncs)
    Station.objects.filter(net=net).update(checked_in_at=timezone.now() - timedelta(days=days_ago))
    return net


def act(client, net, name, **data):
    return client.post(f"/net/{net.pk}/act/{name}/", data, HTTP_HX_REQUEST="true")


def test_new_types_and_their_keys():
    assert parse_check_ins("w4qrs p, kd4abc sh", "fixed") == [
        ("w4qrs", "portable", ""),
        ("kd4abc", "short", ""),
    ]
    # "St" starts a place name; it isn't the Short time key.
    assert parse_check_ins("kd4abc St Clair", "fixed") == [("kd4abc", "fixed", "St Clair")]


def test_same_kind_of_net_is_type_organization_and_place(ncs, office):  # noqa: F811
    """Owner decision 2026-12-27: the same net type, sponsoring organization and place
    (repeater; else frequency; GMRS channel), whatever the net is called."""
    from apps.nets.models import NetType, Organization, Repeater

    ares = Organization.objects.create(name="County ARES")
    club = Organization.objects.create(name="Radio Club")
    weather = NetType.objects.get(code="weather")
    other_type = NetType.objects.exclude(pk=weather.pk).first()
    w4abc = Repeater.objects.create(callsign="W4ABC", frequency_mhz=Decimal("146.8800"))
    w4xyz = Repeater.objects.create(callsign="W4XYZ", frequency_mhz=Decimal("147.1200"))
    same = {"organization": ares, "net_type": weather}
    run(ncs, [office], {"KD4ABC": "fixed", "N4XYZ": "portable"}, days_ago=20,
        name="Tuesday net", repeaters=[w4abc], **same)  # fmt: skip
    run(ncs, [office], {"KD4ABC": "mobile"}, days_ago=6,
        name="Called something else", repeaters=[w4abc, w4xyz], **same)  # fmt: skip
    run(ncs, [office], {"W4OLD": "fixed"}, days_ago=100, repeaters=[w4abc], **same)
    run(ncs, [office], {"K4RPT": "fixed"}, repeaters=[w4xyz], **same)  # another repeater
    run(ncs, [office], {"K4ORG": "fixed"}, repeaters=[w4abc], organization=club,
        net_type=weather)  # fmt: skip
    if other_type is not None:
        run(ncs, [office], {"K4TYP": "fixed"}, repeaters=[w4abc], organization=ares,
            net_type=other_type)  # fmt: skip
    net = service.activate(ncs, "Tonight", [office], repeaters=[w4abc], **same)
    rows = {p["label"]: p for p in regulars.regulars(net)}
    assert {"KD4ABC", "N4XYZ"} <= set(rows)
    assert rows["KD4ABC"]["nets"] == 2 and rows["KD4ABC"]["kind"] == "mobile"
    assert rows["N4XYZ"]["kind"] == "portable"
    assert not {"W4OLD", "K4RPT", "K4ORG", "K4TYP"} & set(rows)
    # Checked in now: off the list.
    service.check_in(net, ncs, "KD4ABC", "fixed")
    assert "KD4ABC" not in {p["label"] for p in regulars.regulars(net)}
    # A longer window brings back the one missing for 100 days.
    regulars.set_window(net, 120, ncs)
    assert regulars.window_days(net) == 120
    assert "W4OLD" in {p["label"] for p in regulars.regulars(net)}


def test_place_without_a_repeater_is_the_frequency(ncs, office):  # noqa: F811
    past = run(ncs, [office], {"KD4ABC": "fixed"})
    Net.objects.filter(pk=past.pk).update(frequency_mhz="146.5200")
    other = run(ncs, [office], {"N4XYZ": "fixed"})
    Net.objects.filter(pk=other.pk).update(frequency_mhz="147.5550")
    net = service.activate(ncs, "Simplex", [office])
    net.frequency_mhz = "146.5200"
    net.save(update_fields=["frequency_mhz"])
    net.refresh_from_db()
    assert {p["label"] for p in regulars.regulars(net)} == {"KD4ABC"}


def test_county_from_where_they_checked_in(ncs, office):  # noqa: F811
    from apps.uls.models import Area

    square = Polygon(((-87, 33), (-86, 33), (-86, 34), (-87, 34), (-87, 33)), srid=4326)
    Area.objects.create(
        kind="county", code="01073", name="Jefferson County", state="AL", geom=MultiPolygon(square)
    )
    past = run(ncs, [office], {"KD4ABC": "fixed", "N4XYZ": "fixed"})
    Station.objects.filter(net=past, callsign="KD4ABC").update(
        location=Point(-86.8, 33.5, srid=4326)
    )
    net = service.activate(ncs, "Tuesday net", [office])
    rows = {p["label"]: p for p in regulars.regulars(net)}
    assert rows["KD4ABC"]["county"] == "Jefferson, AL"
    assert rows["N4XYZ"]["county"] == regulars.NO_COUNTY
    groups = dict(regulars.by_county(list(rows.values())))
    assert list(groups)[-1] == regulars.NO_COUNTY


def test_one_click_check_in_from_the_screen(client, ncs, office):  # noqa: F811
    run(ncs, [office], {"KD4ABC": "portable"})
    net = service.activate(ncs, "Tuesday net", [office])
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Regulars" in page and "KD4ABC" in page
    assert "Check in KD4ABC: Short time" in page
    response = act(client, net, "check_in", callsign="KD4ABC", kind="short")
    assert response.status_code == 200
    station = net.stations.get(callsign="KD4ABC")
    assert station.status == "short" and station.kind_label == "Short time"
    assert response["X-Net-Result"] == "ok"
    # Net control changes the window for this net.
    assert act(client, net, "regulars_days", days="180").status_code == 200
    assert regulars.window_days(net) == 180
    assert act(client, net, "regulars_days", days="7").get("X-Net-Result") == "error"


def test_viewers_see_no_regulars(client, ncs, office):  # noqa: F811
    run(ncs, [office], {"KD4ABC": "fixed"})
    net = service.activate(ncs, "Tuesday net", [office])
    viewer = person("viewer", "KD4VW")
    client.force_login(viewer)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "net-regulars" not in page
