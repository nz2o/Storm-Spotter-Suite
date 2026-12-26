"""pg_stat_statements: query statistics for tuning (2026-12-26 review). The database image
loads the library (shared_preload_libraries in the compose files); the extension's view is
created here. Harmless where the library isn't loaded: the view just can't be read there."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0005_rate_limit_hit")]

    operations = [
        migrations.RunSQL(
            "CREATE EXTENSION IF NOT EXISTS pg_stat_statements",
            "DROP EXTENSION IF EXISTS pg_stat_statements",
        )
    ]
