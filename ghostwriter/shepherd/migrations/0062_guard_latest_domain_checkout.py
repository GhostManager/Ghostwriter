from django.db import migrations


def checkout_guard(condition):
    return f"""
        CREATE OR REPLACE FUNCTION shepherd_protect_checked_out_domain_status() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.domain_status_id IS DISTINCT FROM OLD.domain_status_id
                AND NULLIF(current_setting('hasura.user', true), '') IS NOT NULL
                AND EXISTS (
                    SELECT 1 FROM shepherd_domainstatus
                    WHERE id = OLD.domain_status_id AND domain_status = 'Unavailable'
                )
                AND {condition}
            THEN
                RAISE EXCEPTION 'Release the current checkout before changing inventory status.'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
    """


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0061_protect_checked_out_domain_status")]
    operations = [
        migrations.RunSQL(
            checkout_guard("(SELECT end_date FROM shepherd_history WHERE domain_id = OLD.id ORDER BY id DESC LIMIT 1) >= CURRENT_DATE"),
            reverse_sql=checkout_guard("EXISTS (SELECT 1 FROM shepherd_history WHERE domain_id = OLD.id AND end_date >= CURRENT_DATE)"),
        )
    ]
