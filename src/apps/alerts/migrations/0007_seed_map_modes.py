"""Seed the map mode for heat/cold event types (freeze and frost included); others: auto."""

from django.db import migrations

HEAT = ["Extreme Heat Warning", "Extreme Heat Watch", "Heat Advisory",
        "Excessive Heat Warning", "Excessive Heat Watch"]  # fmt: skip
COLD = ["Extreme Cold Warning", "Extreme Cold Watch", "Cold Weather Advisory",
        "Wind Chill Warning", "Wind Chill Watch", "Wind Chill Advisory",
        "Freeze Warning", "Freeze Watch", "Hard Freeze Warning", "Hard Freeze Watch",
        "Frost Advisory"]  # fmt: skip


def seed(apps, schema_editor):
    EventType = apps.get_model("alerts", "EventType")
    for names, mode in ((HEAT, "heat"), (COLD, "cold")):
        for name in names:
            EventType.objects.filter(name__iexact=name).update(map_mode=mode)


def unseed(apps, schema_editor):
    apps.get_model("alerts", "EventType").objects.update(map_mode="auto")


class Migration(migrations.Migration):
    dependencies = [("alerts", "0006_event_type_map_mode")]

    operations = [migrations.RunPython(seed, unseed)]
