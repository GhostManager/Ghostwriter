"""Remember intentional date clears across callbacks, edits, and raw database writes."""

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("oplog", "0025_preserve_oplog_entry_timestamp_for_noop_updates")]

    operations = [
        migrations.CreateModel(
            name="OplogEntryClearedDate",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("field", models.CharField(choices=[("start_date", "Start date"), ("end_date", "End date")], max_length=10)),
                ("entry", models.ForeignKey(on_delete=django.db.models.deletion.DO_NOTHING, related_name="+", to="oplog.oplogentry")),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=["entry", "field"], name="oplog_unique_cleared_date")],
            },
        ),
        migrations.RunSQL(
            sql="""
                -- Historical audits identify the log and field, but not individual entries.
                -- Preserve existing NULLs for fields known to have been sanitized in the log.
                INSERT INTO oplog_oplogentrycleareddate (entry_id, field)
                SELECT e.id, dates.field
                FROM oplog_oplogentry e
                CROSS JOIN LATERAL (VALUES ('start_date', e.start_date), ('end_date', e.end_date)) AS dates(field, value)
                WHERE dates.value IS NULL AND EXISTS (
                    SELECT 1 FROM oplog_oplogsanitization s
                    WHERE s.oplog_id = e.oplog_id_id AND s.fields ? dates.field
                );

                -- Hasura writes do not run Django signals. Forget the clear in the same
                -- transaction that restores a value, even if another write precedes its webhook.
                CREATE FUNCTION oplog_forget_cleared_date() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF TG_OP = 'DELETE' THEN
                        DELETE FROM oplog_oplogentrycleareddate WHERE entry_id = OLD.id;
                    ELSE
                        DELETE FROM oplog_oplogentrycleareddate WHERE entry_id = NEW.id AND (
                            (field = 'start_date' AND NEW.start_date IS NOT NULL)
                            OR (field = 'end_date' AND NEW.end_date IS NOT NULL)
                        );
                    END IF;
                    RETURN NULL;
                END;
                $$;
                CREATE TRIGGER oplog_forget_restored_date
                AFTER UPDATE OF start_date, end_date ON oplog_oplogentry FOR EACH ROW
                WHEN ((OLD.start_date IS NULL AND NEW.start_date IS NOT NULL)
                   OR (OLD.end_date IS NULL AND NEW.end_date IS NOT NULL))
                EXECUTE FUNCTION oplog_forget_cleared_date();
                CREATE TRIGGER oplog_forget_deleted_entry_dates
                AFTER DELETE ON oplog_oplogentry FOR EACH ROW EXECUTE FUNCTION oplog_forget_cleared_date();
            """,
            reverse_sql="""
                DROP TRIGGER oplog_forget_deleted_entry_dates ON oplog_oplogentry;
                DROP TRIGGER oplog_forget_restored_date ON oplog_oplogentry;
                DROP FUNCTION oplog_forget_cleared_date();
            """,
        ),
    ]
