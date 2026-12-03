from django.db import migrations


def seed(apps, schema_editor):
    apps.get_model("auth", "Group").objects.get_or_create(name="public_safety")


def unseed(apps, schema_editor):
    apps.get_model("auth", "Group").objects.filter(name="public_safety").delete()


class Migration(migrations.Migration):
    """Public safety / EMA / NWS role: sees storm reports' injuries and fatalities."""

    dependencies = [("accounts", "0008_structured_reports")]

    operations = [migrations.RunPython(seed, unseed)]
