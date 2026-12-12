"""Add the recovery flag directly on databases without the interim setting."""

from django.db import migrations, models


def enable_recovery_for_existing_virustotal_burns(apps, schema_editor):
    domain = apps.get_model("shepherd", "Domain")
    domain.objects.using(schema_editor.connection.alias).filter(
        virustotal_burned=True, health_status__health_status="Burned"
    ).update(virustotal_recovery=True)


class Migration(migrations.Migration):
    # Recognize development databases that completed the unreleased migrations.
    replaces = [
        ("shepherd", "0057_domain_virustotal_recovery"),
        ("shepherd", "0058_domain_virustotal_recovery_boolean"),
    ]
    dependencies = [("shepherd", "0056_separate_domain_inventory_from_health")]

    operations = [
        migrations.AddField(
            model_name="domain",
            name="virustotal_recovery",
            field=models.BooleanField(
                "VirusTotal recovery",
                default=False,
                db_default=False,
                help_text="Choose when a clean VirusTotal report can restore Questionable or Burned health to Healthy.",
            ),
        ),
        migrations.RunPython(enable_recovery_for_existing_virustotal_burns, migrations.RunPython.noop),
    ]
