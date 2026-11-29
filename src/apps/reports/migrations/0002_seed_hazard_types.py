"""Seed the hazard buttons from the mobile report screen (FR-131). Admin-editable after."""

from django.db import migrations

HAZARDS = [
    # code, label, magnitude label, unit, order
    ("hail", "Hail", "Hail size", "in", 10),
    ("wind_damage", "Wind damage", "Estimated wind speed", "mph", 20),
    ("flooding", "Flooding", "", "", 30),
    ("tornado_funnel", "Tornado / funnel", "", "", 40),
]


def seed(apps, schema_editor):
    HazardType = apps.get_model("reports", "HazardType")
    for code, label, mag_label, unit, order in HAZARDS:
        HazardType.objects.update_or_create(
            code=code,
            defaults={
                "label": label,
                "magnitude_label": mag_label,
                "magnitude_unit": unit,
                "sort_order": order,
            },
        )


def unseed(apps, schema_editor):
    apps.get_model("reports", "HazardType").objects.filter(code__in=[h[0] for h in HAZARDS]).delete()


class Migration(migrations.Migration):
    dependencies = [("reports", "0001_initial")]

    operations = [migrations.RunPython(seed, unseed)]
