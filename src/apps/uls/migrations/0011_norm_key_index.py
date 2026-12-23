# Built concurrently: uls_license holds over a million rows, and a plain CREATE INDEX would
# block the FCC loads and geocoding while it builds.

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("uls", "0010_manual_lookup"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="license",
            index=models.Index(
                condition=models.Q(("norm_key__isnull", False)),
                fields=["norm_key"],
                name="uls_license_norm",
            ),
        ),
    ]
