"""Add SPC products as a Slack post subject (FR-57).

Hand-written: slack_post is partitioned (unmanaged model). Column and the updated
"exactly one subject" CHECK on both the live table and its archive (ATTACH requires matching
constraint names); only the live table gets the foreign key.
"""

from django.db import migrations

SUBJECTS_5 = "alert_id, storm_report_id, spotter_report_id, text_product_id, spc_product_id"
SUBJECTS_4 = "alert_id, storm_report_id, spotter_report_id, text_product_id"


def one_subject(subjects):
    return f"""
    CHECK (
        CASE WHEN action = 'test'
             THEN num_nonnulls({subjects}) = 0
             ELSE num_nonnulls({subjects}) = 1
        END
    )
"""


SQL = f"""
ALTER TABLE slack_post
    ADD COLUMN spc_product_id bigint NULL
        REFERENCES alerts_spc_product (id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE slack_post DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post ADD CONSTRAINT slack_post_one_subject {one_subject(SUBJECTS_5)};
CREATE INDEX slack_post_spc_product_idx
    ON slack_post (spc_product_id, posted_at DESC) WHERE spc_product_id IS NOT NULL;

ALTER TABLE slack_post_archive ADD COLUMN spc_product_id bigint NULL;
ALTER TABLE slack_post_archive DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post_archive ADD CONSTRAINT slack_post_one_subject {one_subject(SUBJECTS_5)};
"""

REVERSE_SQL = f"""
ALTER TABLE slack_post_archive DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post_archive DROP COLUMN spc_product_id;
ALTER TABLE slack_post_archive ADD CONSTRAINT slack_post_one_subject {one_subject(SUBJECTS_4)};
DROP INDEX slack_post_spc_product_idx;
ALTER TABLE slack_post DROP CONSTRAINT slack_post_one_subject;
ALTER TABLE slack_post DROP COLUMN spc_product_id;
ALTER TABLE slack_post ADD CONSTRAINT slack_post_one_subject {one_subject(SUBJECTS_4)};
"""


class Migration(migrations.Migration):
    dependencies = [("slack", "0006_spc_stream"), ("alerts", "0004_spc_products")]

    operations = [migrations.RunSQL(SQL, reverse_sql=REVERSE_SQL)]
