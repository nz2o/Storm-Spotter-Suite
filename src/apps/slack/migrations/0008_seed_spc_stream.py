"""Seed the SPC stream: disabled, every product ticked, lowest category (any overlap)."""

from django.db import migrations

PRODUCTS = ["D1", "D2", "D3", "D48", "MD", "FW1", "FW2"]


def seed(apps, schema_editor):
    apps.get_model("slack", "RelayStream").objects.get_or_create(
        code="spc", defaults={"product_types": PRODUCTS, "spc_min_category": "TSTM"}
    )


def unseed(apps, schema_editor):
    apps.get_model("slack", "RelayStream").objects.filter(code="spc").delete()


class Migration(migrations.Migration):
    dependencies = [("slack", "0007_slack_post_spc_product")]

    operations = [migrations.RunPython(seed, unseed)]
