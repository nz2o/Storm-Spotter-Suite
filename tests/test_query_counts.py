"""Query counts that mustn't grow with the data (database review, 2026-12-26): each of these
was a query per person, per alert version, or per count."""

import uuid
from datetime import timedelta

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts import presence
from apps.accounts.models import SavedPlace, User, UserPresence
from apps.alerts.models import Alert, AlertVersion, EventType, Zone
from apps.alerts.offices import zones_union, zones_unions
from apps.core import playback
from apps.uls import config as uls_config
from apps.uls.models import Geocode, License
from apps.whereabouts import resolve

pytestmark = pytest.mark.django_db
NOW = timezone.now()
HOME = Point(-86.8, 33.5, srid=4326)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    cache.clear()
    monkeypatch.setattr(resolve, "_aprs", lambda minutes: [])
    yield
    cache.clear()


def at_home(n, start=0):
    """n approved members whose status is Home, at their saved Home."""
    users = []
    for i in range(start, start + n):
        u = User.objects.create_user(f"home{i}", password="x", first_name="Pat",
                                     last_name=f"Home{i}", callsign=f"K{i}HOM",
                                     approval_status=User.Approval.APPROVED)  # fmt: skip
        SavedPlace.objects.create(user=u, kind="home", name="Home", location=HOME)
        UserPresence.objects.create(user=u, status="home", location=HOME, located_at=NOW,
                                    source="app")  # fmt: skip
        users.append(u)
    return users


def queries(fn):
    cache.clear()
    with CaptureQueriesContext(connection) as q:
        result = fn()
    return len(q.captured_queries), result


# --- people at Home or Work: their saved place came one query each -------------------------


def test_positions_dont_query_per_person_at_home():
    at_home(3)
    few, people = queries(resolve.gather)
    at_home(6, start=3)
    many, people = queries(resolve.gather)
    assert many == few
    placed = [p for p in people.values() if p.user_id]
    assert len(placed) == 9 and all(p.positions[0][1] == "place" for p in placed)


def test_net_roster_doesnt_query_per_person_at_home():
    ids = [u.pk for u in at_home(3)]
    few, _ = queries(lambda: presence.for_net(ids))
    ids += [u.pk for u in at_home(6, start=3)]
    many, out = queries(lambda: presence.for_net(ids))
    assert many == few
    assert all(out[i]["live"]["colour"] == "static" for i in ids)


# --- playback: one union query for every zone-based version --------------------------------


def square(x, y, r=0.2):
    return MultiPolygon(Polygon.from_bbox((x - r, y - r, x + r, y + r)), srid=4326)


def test_zone_unions_in_one_query_match_one_at_a_time():
    for i in range(6):
        Zone.objects.create(ugc=f"ALZ{i:03d}", name=f"Z{i}", zone_type="forecast",
                            geom=square(-87 + i * 0.3, 33))  # fmt: skip
    sets = [("ALZ000",), ("ALZ000", "ALZ001"), ("ALZ002", "ALZ003", "ALZ005"), ("ALZ999",)]
    with CaptureQueriesContext(connection) as q:
        got = zones_unions(sets + [("ALZ000",)])
    assert len(q.captured_queries) == 1
    assert got[("ALZ999",)] is None  # no shape cached for it
    for s in sets[:3]:
        assert got[s].equals(zones_union(list(s))) and got[s].srid == 4326


def test_playback_queries_dont_grow_with_zone_alerts():
    Zone.objects.create(ugc="ALZ023", name="Jefferson", zone_type="forecast", geom=square(-87, 33))
    Zone.objects.create(ugc="ALZ024", name="Shelby", zone_type="forecast", geom=square(-86.6, 33))
    event = EventType.objects.get(name="Wind Advisory")

    def advisories(n, start):
        for i in range(start, start + n):
            a = Alert.objects.create(
                event_key=f"adv-{i}",
                event_type=event,
                first_sent_at=NOW,
                last_sent_at=NOW,
                expires_at=NOW + timedelta(hours=2),
            )
            for k in range(2):
                v = AlertVersion.objects.create(
                    alert=a, sent_at=NOW + timedelta(minutes=k), cap_id=f"adv-{i}-{k}",
                    message_type="Alert" if k == 0 else "Update",
                    expires_at=NOW + timedelta(hours=2), raw={"geometry": None},
                    content_sha256="0" * 64, received_at=NOW,
                    affected_zones=["ALZ023"] if i % 2 else ["ALZ024", "ALZ023"],
                )  # fmt: skip
            a.latest_version = v
            a.save()

    window = (NOW - timedelta(minutes=10), NOW + timedelta(hours=1))
    advisories(2, 0)
    few, data = queries(lambda: playback.alert_intervals(*window))
    advisories(8, 2)
    many, data = queries(lambda: playback.alert_intervals(*window))
    assert many == few
    assert len(data["alerts"]) == 10 and len(data["geometries"]) == 2


# --- FCC addresses on the people layer: numbers, not geometry objects ----------------------


def license_row(usi, lon, lat, **fields):
    return License.objects.create(
        usi=usi, callsign=f"K{usi}AB", raw_key=uuid.uuid4(), loaded_at=NOW,
        location=Point(lon, lat, srid=4326), precision="address", **fields,
    )  # fmt: skip


def test_fcc_fallback_coordinates(monkeypatch):
    monkeypatch.setattr(uls_config, "services", lambda cfg=None: ["amateur"])
    license_row(1, -86.81234, 33.51234, name="PAT ONE")
    rows, more = resolve.fcc_fallback("everyone", (-87, 33, -86, 34), set(), 10)
    ((person, source, at, lat, lon),) = rows
    assert (source, lat, lon, more) == ("uls", 33.51234, -86.81234, False)
    assert isinstance(lat, float) and person.amateur == "K1AB"


# --- the ULS status panel's counts (two queries now, not five) ----------------------------


def test_uls_status_counts():
    from apps.uls import console

    license_row(1, -86.8, 33.5, area_county="01073")
    license_row(2, -86.8, 33.5, area_county="")
    license_row(3, -86.8, 33.5, service="gmrs", area_county="01073")
    License.objects.create(usi=4, callsign="K4XYZ", raw_key=uuid.uuid4(), loaded_at=NOW)
    Geocode.objects.create(norm_key=uuid.uuid4(), normalized="1 MAIN", looked_up_at=NOW,
                           location=HOME)  # fmt: skip
    Geocode.objects.create(norm_key=uuid.uuid4(), normalized="2 MAIN", looked_up_at=NOW)
    status = console._status(uls_config.get())
    assert (status["licenses"], status["placed"], status["placed_areas"]) == (4, 3, 2)
    assert (status["cache"], status["cache_found"]) == (2, 1)
    held = {s["key"]: s["held"] for s in status["services"]}
    assert held == {"amateur": 3, "gmrs": 1}
