"""Drop the varchar_pattern_ops index Django adds beside aprsmon_station's varchar primary key.

Nothing searches callsigns by prefix, and on this table every extra index is written on each
non-HOT update. A separate migration because Django creates that index at the very end of
the migration that creates the table (deferred SQL), after any RunSQL in it.
"""

from django.db import migrations

SQL = """
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT indexname FROM pg_indexes
             WHERE tablename = 'aprsmon_station' AND indexname LIKE 'aprsmon_station_callsign_%_like'
    LOOP
        EXECUTE format('DROP INDEX %I', r.indexname);
    END LOOP;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("aprsmon", "0001_initial")]

    operations = [migrations.RunSQL(SQL, reverse_sql=migrations.RunSQL.noop)]
