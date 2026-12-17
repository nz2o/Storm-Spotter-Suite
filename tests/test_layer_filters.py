"""Filterable layers (FR-12): alerts by kind (warning, watch, advisory, other)."""

import pytest

from apps.alerts.models import EventType
from apps.core import mapdata
from tests.test_live_map import make_alert

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("name", "vtec", "type_sig", "expected"),
    [
        ("Tornado Warning", "W", "", "W"),
        ("Severe Thunderstorm Watch", "A", "", "A"),
        ("Wind Advisory", "Y", "", "Y"),
        ("Flood Statement", "S", "", "S"),
        ("Special Weather Statement", "", "", "S"),  # no VTEC: by name
        ("Extreme Cold Warning", "", "", "W"),
        ("Winter Storm Watch", "", "A", "A"),  # the event type's own code
        ("Hazardous Weather Outlook", "", "", "S"),
        ("Frost Advisory", "y", "", "Y"),  # any case
        ("Test Message", "O", "", "S"),  # outlook and others: statements & other
    ],
)
def test_alert_sig(name, vtec, type_sig, expected):
    EventType.objects.get_or_create(name=name)
    EventType.objects.filter(name=name).update(significance=type_sig)
    alert = make_alert(name, f"k-{name}")
    alert.vtec_significance = vtec
    alert.save(update_fields=["vtec_significance"])
    alert.refresh_from_db()
    assert mapdata.alert_sig(alert) == expected


def test_map_data_and_playback_carry_the_kind():
    from apps.core import playback
    from tests.test_playback import BIG, m
    from tests.test_playback import alert as past_alert

    assert mapdata.alert_feature(make_alert("Tornado Warning", "tw-1"))["properties"]["sig"] == "W"
    past_alert("KBMX.SV.W.0009.2026", name="Severe Thunderstorm Warning",
               versions=[(0, "Alert", BIG, 30, "NEW")])  # fmt: skip
    data = playback.alert_intervals(m(-10), m(60))
    assert [a["sig"] for a in data["alerts"]] == ["W"]
