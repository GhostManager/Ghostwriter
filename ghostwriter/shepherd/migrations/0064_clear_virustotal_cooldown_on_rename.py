from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0063_domain_virustotal_retry_after")]
    operations = [
        migrations.RunSQL(
            """
            CREATE FUNCTION shepherd_clear_virustotal_cooldown() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                NEW.virustotal_retry_after := NULL;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER shepherd_clear_virustotal_cooldown_on_rename
            BEFORE UPDATE OF name ON shepherd_domain
            FOR EACH ROW WHEN (
                NEW.virustotal_retry_after IS NOT NULL AND
                lower(replace(OLD.name, ' ', '')) <> lower(replace(NEW.name, ' ', ''))
            ) EXECUTE FUNCTION shepherd_clear_virustotal_cooldown();
            """,
            reverse_sql="""
            DROP TRIGGER shepherd_clear_virustotal_cooldown_on_rename ON shepherd_domain;
            DROP FUNCTION shepherd_clear_virustotal_cooldown();
            """,
        ),
    ]
