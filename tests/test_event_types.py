"""Admin-editable event-type emoji (FR-112) and map colours (FR-88)."""

import pytest

from apps.alerts.models import EventType
from apps.slack import maps

pytestmark = pytest.mark.django_db


def test_migration_seeds_all_nws_colours_and_keeps_emoji():
    tornado = EventType.objects.get(name="Tornado Warning")
    assert (tornado.color_hex, tornado.priority, tornado.emoji) == ("#FF0000", 2, "🌪️⚠️")
    assert EventType.objects.exclude(color_hex="").count() >= 111
    # Seeded from the NWS table even though it had no emoji seed:
    assert EventType.objects.get(name="Tsunami Warning").color_hex == "#FD6347"


def test_configured_colour_wins_over_nws_default():
    assert maps.hazard_style("Tornado Warning", True, color="#00ff00").outline == "#00FF00"
    assert maps.hazard_style("Tornado Warning", True, color="").outline == "#FF0000"


@pytest.mark.urls("spotter.urls_admin")
class TestConsolePage:
    def test_lists_and_searches(self, admin_client):
        old = admin_client.get("/config/event-types/")
        assert old["Location"] == "/config/map/?open=event-types#event-types"
        page = admin_client.get("/config/map/?open=event-types").content.decode()
        assert 'id="event-types" open' in page and 'id="map-layers"' in page
        assert "Tornado Warning" in page and "Wind Advisory" in page
        partial = admin_client.get("/config/event-types/?q=tornado", HTTP_HX_REQUEST="true")
        text = partial.content.decode()
        assert "Tornado Warning" in text and "Wind Advisory" not in text
        assert "<html" not in text  # htmx gets rows only

    def test_save_emoji_and_colour(self, admin_client, admin_user):
        event = EventType.objects.get(name="Wind Advisory")
        prefix = f"e{event.id}"
        response = admin_client.post(
            f"/config/event-types/{event.id}/",
            {
                f"{prefix}-emoji": "🌬️",
                f"{prefix}-color_hex": "#a0b0c0",
                f"{prefix}-map_mode": "plain",
                f"{prefix}-is_active": "on",
            },
        )
        assert b"Saved" in response.content
        event.refresh_from_db()
        assert (event.emoji, event.color_hex, event.modified_by) == ("🌬️", "#A0B0C0", admin_user)
        assert event.map_mode == "plain"

    def test_invalid_colour_rejected(self, admin_client):
        event = EventType.objects.get(name="Wind Advisory")
        prefix = f"e{event.id}"
        response = admin_client.post(
            f"/config/event-types/{event.id}/",
            {
                f"{prefix}-emoji": "x",
                f"{prefix}-color_hex": "red",
                f"{prefix}-map_mode": "auto",
                f"{prefix}-is_active": "on",
            },
        )
        assert b"Use a colour like" in response.content
        event.refresh_from_db()
        assert event.color_hex == "#D2B48C"

    def test_reset_to_nws_colour(self, admin_client):
        event = EventType.objects.get(name="Tornado Watch")
        EventType.objects.filter(id=event.id).update(color_hex="#123456")
        admin_client.post(f"/config/event-types/{event.id}/reset-color/")
        event.refresh_from_db()
        assert event.color_hex == "#FFFF00"

    def test_blank_colour_picker_starts_at_default_grey(self, admin_client):
        event = EventType.objects.create(name="Brand New Hazard")
        page = admin_client.get("/config/event-types/?q=brand", HTTP_HX_REQUEST="true").content
        assert f'value="{maps.DEFAULT_HAZARD_HEX}"'.encode() in page
        assert event.color_hex == ""


def test_map_modes_seeded_including_freeze_and_frost():
    modes = dict(EventType.objects.values_list("name", "map_mode"))
    assert modes["Freeze Warning"] == "cold" and modes["Freeze Watch"] == "cold"
    assert modes["Frost Advisory"] == "cold" and modes["Extreme Cold Warning"] == "cold"
    assert modes["Heat Advisory"] == "heat" and modes["Extreme Heat Warning"] == "heat"
    assert modes["Tornado Warning"] == "auto" and modes["Wind Advisory"] == "auto"
