"""Existing reports in the structured form: one observation each from their old hazard,
location mode from how the point was set; new hazard groups for non-severe / misc."""

from django.db import migrations


def forward(apps, schema_editor):
    HazardType = apps.get_model("reports", "HazardType")
    SpotterReport = apps.get_model("reports", "SpotterReport")
    Observation = apps.get_model("reports", "Observation")
    HazardType.objects.get_or_create(
        code="non_severe", defaults={"label": "Non-severe weather", "sort_order": 50}
    )
    HazardType.objects.get_or_create(
        code="misc", defaults={"label": "Power, traffic, safety", "sort_order": 60}
    )
    for report in SpotterReport.objects.all().iterator():
        report.location_mode = "device" if report.location_source == "device" else "map_tap"
        report.save(update_fields=["location_mode"])
        code = report.hazard_id
        if code == "hail":
            obs = {"kind": "hail", "value": report.magnitude or 0.25, "method": "measured"}
        elif code == "wind_damage" and report.magnitude is not None:
            obs = {"kind": "wind", "value": report.magnitude, "method": "measured"}
        elif code == "wind_damage":
            obs = {"kind": "damage_wind", "description": report.notes or "Wind damage reported"}
        elif code == "flooding":
            obs = {"kind": "flooding", "detail": "other"}
        elif code == "tornado_funnel":
            obs = {"kind": "tornado_uncertain"}
        else:
            continue
        Observation.objects.get_or_create(report=report, kind=obs.pop("kind"), defaults=obs)


class Migration(migrations.Migration):
    dependencies = [("reports", "0005_structured_reports")]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
