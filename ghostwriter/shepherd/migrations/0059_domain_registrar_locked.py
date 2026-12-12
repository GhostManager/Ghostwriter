from django.db import migrations, models


def backfill_namecheap_locks(apps, schema_editor):
    Domain = apps.get_model("shepherd", "Domain")
    Domain.objects.using(schema_editor.connection.alias).filter(
        registrar="Namecheap",
        health_status__health_status="Burned",
        virustotal_burned=False,
        burned_explanation=(
            "<p>Namecheap has locked the domain. This is usually the result of a legal complaint "
            "related to phishing/malicious activities.</p>"
        ),
    ).update(registrar_locked=True)


class Migration(migrations.Migration):
    # Preserve the column and its values on development databases with both interim migrations.
    replaces = [
        ("shepherd", "0059_domain_namecheap_locked"),
        ("shepherd", "0060_rename_domain_registrar_locked"),
    ]
    dependencies = [("shepherd", "0058_reset_recovery_on_health_change")]
    operations = [
        migrations.AddField(
            model_name="domain",
            name="registrar_locked",
            field=models.BooleanField(default=False, db_default=False, editable=False),
        ),
        migrations.RunPython(backfill_namecheap_locks, migrations.RunPython.noop),
    ]
