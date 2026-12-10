from django.db import migrations


def burn_trigger(reset_recovery):
    return f"""
CREATE OR REPLACE FUNCTION shepherd_clear_domain_virustotal_burn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.health_status_id IS DISTINCT FROM OLD.health_status_id
        AND (OLD.virustotal_burned OR NOT NEW.virustotal_burned) THEN
        NEW.virustotal_burned := FALSE;
        {"NEW.virustotal_recovery := FALSE;" if reset_recovery else ""}
    END IF;
    RETURN NEW;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0057_virustotal_recovery_flag")]
    operations = [migrations.RunSQL(burn_trigger(True), reverse_sql=burn_trigger(False))]
