from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0060_domain_virustotal_review_revision")]
    operations = [
        migrations.RunSQL(
            """
            CREATE FUNCTION shepherd_protect_checked_out_domain_status() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.domain_status_id IS DISTINCT FROM OLD.domain_status_id
                    AND NULLIF(current_setting('hasura.user', true), '') IS NOT NULL
                    AND EXISTS (
                        SELECT 1 FROM shepherd_domainstatus
                        WHERE id = OLD.domain_status_id AND domain_status = 'Unavailable'
                    )
                    AND EXISTS (
                        SELECT 1 FROM shepherd_history
                        WHERE domain_id = OLD.id AND end_date >= CURRENT_DATE
                    )
                THEN
                    RAISE EXCEPTION 'Release the current checkout before changing inventory status.'
                        USING ERRCODE = 'check_violation';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER shepherd_domain_protect_checked_out_status
            BEFORE UPDATE OF domain_status_id ON shepherd_domain
            FOR EACH ROW EXECUTE FUNCTION shepherd_protect_checked_out_domain_status();
            """,
            reverse_sql="""
            DROP TRIGGER shepherd_domain_protect_checked_out_status ON shepherd_domain;
            DROP FUNCTION shepherd_protect_checked_out_domain_status();
            """,
        ),
    ]
