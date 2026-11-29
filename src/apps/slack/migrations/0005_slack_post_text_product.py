"""Add text products (e.g. HWO) as a Slack post subject.

Hand-written: slack_post is partitioned (unmanaged model). The column and the updated
"exactly one subject" CHECK go on both the live table and its archive (ATTACH requires
matching constraint names); only the live table gets the foreign key.
"""

from django.db import migrations

ONE_SUBJECT = """
    CHECK (
        CASE WHEN action = 'test'
             THEN num_nonnulls(alert_id, storm_report_id, spotter_report_id, text_product_id) = 0
             ELSE num_nonnulls(alert_id, storm_report_id, spotter_report_id, text_product_id) = 1
        END
    )
"""
OLD_ONE_SUBJECT = """
    CHECK (
        CASE WHEN action = 'test'
             THEN num_nonnulls(alert_id, storm_report_id, spotter_report_id) = 0
             ELSE num_nonnulls(alert_id, storm_report_id, spotter_report_id) = 1
        END
    )
"""

SQL = f"""
ALTER TABLE slack_post
    ADD COLUMN text_product_id bigint NULL
        REFERENCES alerts_text_product (id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE slack_post DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post ADD CONSTRAINT slack_post_one_subject {ONE_SUBJECT};

ALTER TABLE slack_post_archive ADD COLUMN text_product_id bigint NULL;
ALTER TABLE slack_post_archive DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post_archive ADD CONSTRAINT slack_post_one_subject {ONE_SUBJECT};
"""

REVERSE_SQL = f"""
ALTER TABLE slack_post_archive DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post_archive DROP COLUMN text_product_id;
ALTER TABLE slack_post_archive ADD CONSTRAINT slack_post_one_subject {OLD_ONE_SUBJECT};
ALTER TABLE slack_post DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post DROP COLUMN text_product_id;
ALTER TABLE slack_post ADD CONSTRAINT slack_post_one_subject {OLD_ONE_SUBJECT};
"""


class Migration(migrations.Migration):
    dependencies = [("slack", "0004_stream_baseline"), ("alerts", "0001_initial")]

    operations = [migrations.RunSQL(SQL, reverse_sql=REVERSE_SQL)]
