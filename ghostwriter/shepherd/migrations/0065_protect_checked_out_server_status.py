from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0064_clear_virustotal_cooldown_on_rename")]
    operations = [
        migrations.RunSQL(
            """
            CREATE FUNCTION shepherd_protect_checked_out_server_status() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.server_status_id IS DISTINCT FROM OLD.server_status_id
                    AND NULLIF(current_setting('hasura.user', true), '') IS NOT NULL
                    AND EXISTS (
                        SELECT 1 FROM shepherd_serverstatus
                        WHERE id = OLD.server_status_id AND server_status = 'Unavailable'
                    )
                    AND (SELECT end_date FROM shepherd_serverhistory
                         WHERE server_id = OLD.id ORDER BY id DESC LIMIT 1) >= CURRENT_DATE
                THEN
                    RAISE EXCEPTION 'Release the current checkout before changing inventory status.'
                        USING ERRCODE = 'check_violation';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER shepherd_staticserver_protect_checked_out_status
            BEFORE UPDATE OF server_status_id ON shepherd_staticserver
            FOR EACH ROW EXECUTE FUNCTION shepherd_protect_checked_out_server_status();
            """,
            reverse_sql="""
            DROP TRIGGER shepherd_staticserver_protect_checked_out_status ON shepherd_staticserver;
            DROP FUNCTION shepherd_protect_checked_out_server_status();
            """,
        ),
    ]
