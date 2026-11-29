from django.db import migrations

TABLES = ["accounts_login_event", "slack_post"]


def seed(apps, schema_editor):
    RetentionPolicy = apps.get_model("core", "RetentionPolicy")
    for table in TABLES:
        RetentionPolicy.objects.get_or_create(
            table_name=table, defaults={"archive_after_months": 12, "archive_keep_months": 24}
        )


def unseed(apps, schema_editor):
    apps.get_model("core", "RetentionPolicy").objects.filter(table_name__in=TABLES).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]

    operations = [migrations.RunPython(seed, unseed)]
