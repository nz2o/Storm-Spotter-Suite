"""Re-key stored SPC outlooks so one series = one Valid period (was: one expiry time).

Day 1-3 and fire weather: "<kind>-<VALID UTC YYYY-MM-DDTHH:MM>". Day 4-8 and MDs unchanged.
"""

from datetime import UTC

from django.db import migrations

BY_VALID = ("D1", "D2", "D3", "FW1", "FW2")


def rekey(apps, schema_editor):
    SpcProduct = apps.get_model("alerts", "SpcProduct")
    for product in SpcProduct.objects.filter(kind__in=BY_VALID, valid_from__isnull=False):
        product.series_key = f"{product.kind}-{product.valid_from.astimezone(UTC):%Y-%m-%dT%H:%M}"
        product.save(update_fields=["series_key"])


def back(apps, schema_editor):
    SpcProduct = apps.get_model("alerts", "SpcProduct")
    for product in SpcProduct.objects.filter(kind__in=BY_VALID, valid_to__isnull=False):
        product.series_key = f"{product.kind}-{product.valid_to.astimezone(UTC):%Y-%m-%dT%H:%M}"
        product.save(update_fields=["series_key"])


class Migration(migrations.Migration):
    dependencies = [("alerts", "0007_seed_map_modes")]

    operations = [migrations.RunPython(rekey, back)]
