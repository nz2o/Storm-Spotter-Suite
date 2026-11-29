"""Seed common NWS alert event types with VTEC codes and a default emoji pair (FR-112 seed).

Phenomenon emoji first, then a level marker: 🔭 watch, ⚠️ warning, ℹ️ advisory/statement.
Unknown event types are inserted automatically at ingest with no emoji (relay falls back
to ⚠️). Admin editing of this table comes with FR-112 in MVP2.
"""

from django.db import migrations

# name, VTEC phenomenon, VTEC significance, emoji
EVENT_TYPES = [
    ("Tornado Warning", "TO", "W", "🌪️⚠️"),
    ("Tornado Watch", "TO", "A", "🌪️🔭"),
    ("Severe Thunderstorm Warning", "SV", "W", "⛈️⚠️"),
    ("Severe Thunderstorm Watch", "SV", "A", "⛈️🔭"),
    ("Severe Weather Statement", "", "", "⛈️ℹ️"),
    ("Special Weather Statement", "", "", "🌦️ℹ️"),
    ("Flash Flood Warning", "FF", "W", "🌊⚠️"),
    ("Flash Flood Watch", "FF", "A", "🌊🔭"),
    ("Flash Flood Statement", "", "", "🌊ℹ️"),
    ("Flood Warning", "", "W", "🌊⚠️"),
    ("Flood Watch", "FA", "A", "🌊🔭"),
    ("Flood Advisory", "", "Y", "🌊ℹ️"),
    ("Flood Statement", "", "", "🌊ℹ️"),
    ("Coastal Flood Warning", "CF", "W", "🌊⚠️"),
    ("Coastal Flood Advisory", "CF", "Y", "🌊ℹ️"),
    ("Storm Surge Warning", "SS", "W", "🌊⚠️"),
    ("Storm Surge Watch", "SS", "A", "🌊🔭"),
    ("Hurricane Warning", "HU", "W", "🌀⚠️"),
    ("Hurricane Watch", "HU", "A", "🌀🔭"),
    ("Tropical Storm Warning", "TR", "W", "🌀⚠️"),
    ("Tropical Storm Watch", "TR", "A", "🌀🔭"),
    ("Winter Storm Warning", "WS", "W", "❄️⚠️"),
    ("Winter Storm Watch", "WS", "A", "❄️🔭"),
    ("Winter Weather Advisory", "WW", "Y", "❄️ℹ️"),
    ("Blizzard Warning", "BZ", "W", "🌨️⚠️"),
    ("Ice Storm Warning", "IS", "W", "🧊⚠️"),
    ("Lake Effect Snow Warning", "LE", "W", "❄️⚠️"),
    ("Extreme Cold Warning", "EC", "W", "🥶⚠️"),
    ("Extreme Cold Watch", "EC", "A", "🥶🔭"),
    ("Cold Weather Advisory", "CW", "Y", "🥶ℹ️"),
    ("Freeze Warning", "FZ", "W", "🥶⚠️"),
    ("Freeze Watch", "FZ", "A", "🥶🔭"),
    ("Frost Advisory", "FR", "Y", "🥶ℹ️"),
    ("Extreme Heat Warning", "EH", "W", "🥵⚠️"),
    ("Extreme Heat Watch", "EH", "A", "🥵🔭"),
    ("Heat Advisory", "HT", "Y", "🥵ℹ️"),
    ("High Wind Warning", "HW", "W", "💨⚠️"),
    ("High Wind Watch", "HW", "A", "💨🔭"),
    ("Wind Advisory", "WI", "Y", "💨ℹ️"),
    ("Dense Fog Advisory", "FG", "Y", "🌫️ℹ️"),
    ("Dust Storm Warning", "DS", "W", "🌫️⚠️"),
    ("Red Flag Warning", "FW", "W", "🔥⚠️"),
    ("Fire Weather Watch", "FW", "A", "🔥🔭"),
    ("Air Quality Alert", "", "", "😷ℹ️"),
    ("High Surf Advisory", "SU", "Y", "🌊ℹ️"),
    ("Rip Current Statement", "RP", "S", "🏊ℹ️"),
    ("Beach Hazards Statement", "BH", "S", "🏖️ℹ️"),
    ("Small Craft Advisory", "SC", "Y", "⛵ℹ️"),
    ("Gale Warning", "GL", "W", "⛵⚠️"),
    ("Special Marine Warning", "MA", "W", "⛵⚠️"),
]


def seed(apps, schema_editor):
    EventType = apps.get_model("alerts", "EventType")
    for name, phenomenon, significance, emoji in EVENT_TYPES:
        EventType.objects.update_or_create(
            name=name,
            defaults={"phenomenon": phenomenon, "significance": significance, "emoji": emoji},
        )


def unseed(apps, schema_editor):
    names = [row[0] for row in EVENT_TYPES]
    apps.get_model("alerts", "EventType").objects.filter(name__in=names, alerts__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("alerts", "0002_zones_and_office_states")]

    operations = [migrations.RunPython(seed, unseed)]
