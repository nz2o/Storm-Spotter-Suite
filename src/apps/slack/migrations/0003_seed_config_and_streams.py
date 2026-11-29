"""Seed the single Slack config row (bot mode) and the three relay streams, all disabled."""

from django.db import migrations


def seed(apps, schema_editor):
    SlackConfig = apps.get_model("slack", "SlackConfig")
    RelayStream = apps.get_model("slack", "RelayStream")
    SlackConfig.objects.get_or_create(id=1, defaults={"delivery_method": "bot"})
    RelayStream.objects.get_or_create(code="alerts", defaults={"product_types": ["HWO"]})
    RelayStream.objects.get_or_create(code="lsr", defaults={"product_types": ["LSR"]})
    RelayStream.objects.get_or_create(code="spotter", defaults={"product_types": []})


def unseed(apps, schema_editor):
    apps.get_model("slack", "RelayStream").objects.all().delete()
    apps.get_model("slack", "SlackConfig").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("slack", "0002_slack_post_partitioned")]

    operations = [migrations.RunPython(seed, unseed)]
