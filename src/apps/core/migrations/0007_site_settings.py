"""Settings that replace env variables (apps.core.conf, owner request 2026-12-27):
a description on each core_site_setting row, when env values were first seen, and the change
history, filled by a trigger so changes made with SQL are recorded too."""

from django.db import migrations, models

TRIGGER = r"""
CREATE OR REPLACE FUNCTION core_site_setting_audit() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    app_user text := nullif(current_setting('sss.app_user', true), '');
    old_v jsonb;
    new_v jsonb;
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        old_v := CASE WHEN OLD.is_secret THEN '"***"'::jsonb ELSE OLD.value END;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        new_v := CASE WHEN NEW.is_secret THEN '"***"'::jsonb ELSE NEW.value END;
        IF TG_OP = 'UPDATE' AND OLD.value = NEW.value AND OLD.is_secret = NEW.is_secret THEN
            RETURN NEW;  -- only the description or timestamp changed
        END IF;
    END IF;
    INSERT INTO core_site_setting_history
        (key, action, old_value, new_value, changed_at, db_user, app_user_id)
    VALUES (
        COALESCE(NEW.key, OLD.key),
        lower(TG_OP),
        old_v,
        new_v,
        now(),
        session_user,
        COALESCE(
            app_user::bigint,
            CASE
                WHEN TG_OP = 'INSERT' THEN NEW.updated_by_id
                -- The app stamps updated_at; an UPDATE that didn't was made with SQL.
                WHEN TG_OP = 'UPDATE' AND NEW.updated_at IS DISTINCT FROM OLD.updated_at
                    AND NEW.updated_at <> now() THEN NEW.updated_by_id
            END
        )
    );
    RETURN COALESCE(NEW, OLD);
END;
$$;

-- A value changed with SQL counts as the newest (last modified wins against the env file).
CREATE OR REPLACE FUNCTION core_site_setting_stamp() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.value IS DISTINCT FROM OLD.value AND NEW.updated_at = OLD.updated_at THEN
        NEW.updated_at := now();
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER core_site_setting_stamp
BEFORE UPDATE ON core_site_setting
FOR EACH ROW EXECUTE FUNCTION core_site_setting_stamp();

CREATE TRIGGER core_site_setting_audit
AFTER INSERT OR UPDATE OR DELETE ON core_site_setting
FOR EACH ROW EXECUTE FUNCTION core_site_setting_audit();

COMMENT ON TABLE core_site_setting IS
    'Site settings. Rows "conf.<NAME>" replace env variables (see description); secret values '
    'are encrypted by the app. Change with care: every change is recorded in '
    'core_site_setting_history, and running services pick it up within seconds only when '
    'made through Config or manage.py config, within a minute when made with SQL.';
COMMENT ON TABLE core_site_setting_history IS
    'Every change to core_site_setting, written by trigger core_site_setting_audit; secrets '
    'masked.';
"""

DROP = """
DROP TRIGGER IF EXISTS core_site_setting_audit ON core_site_setting;
DROP FUNCTION IF EXISTS core_site_setting_audit();
DROP TRIGGER IF EXISTS core_site_setting_stamp ON core_site_setting;
DROP FUNCTION IF EXISTS core_site_setting_stamp();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0006_pg_stat_statements")]

    operations = [
        migrations.AddField(
            model_name="sitesetting",
            name="description",
            field=models.TextField(
                blank=True,
                default="",
                help_text="What the setting is (for whoever reads the table)",
            ),
        ),
        migrations.CreateModel(
            name="EnvSeen",
            fields=[
                (
                    "name",
                    models.CharField(
                        help_text="Env variable", max_length=100, primary_key=True, serialize=False
                    ),
                ),
                ("fingerprint", models.CharField(max_length=64)),
                ("first_seen_at", models.DateTimeField()),
            ],
            options={"db_table": "core_env_seen"},
        ),
        migrations.CreateModel(
            name="SiteSettingHistory",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("key", models.CharField(max_length=100)),
                (
                    "action",
                    models.CharField(
                        choices=[("insert", "Insert"), ("update", "Update"), ("delete", "Delete")],
                        max_length=6,
                    ),
                ),
                ("old_value", models.JSONField(blank=True, null=True)),
                ("new_value", models.JSONField(blank=True, null=True)),
                ("changed_at", models.DateTimeField()),
                (
                    "db_user",
                    models.CharField(help_text="The database login that made it", max_length=63),
                ),
                (
                    "app_user_id",
                    models.BigIntegerField(
                        blank=True,
                        help_text="The app account, when made through the app",
                        null=True,
                    ),
                ),
            ],
            options={
                "db_table": "core_site_setting_history",
                "ordering": ["-changed_at", "-id"],
                "indexes": [
                    models.Index(fields=["key", "-changed_at"], name="core_setting_history_key")
                ],
            },
        ),
        migrations.RunSQL(TRIGGER, DROP),
    ]
