from django.db import migrations


def backfill_domain_statuses(apps, schema_editor):
    domains = apps.get_model("shepherd", "Domain").objects.using(schema_editor.connection.alias)
    for field, model, label in (
        ("domain_status", "DomainStatus", "Available"),
        ("health_status", "HealthStatus", "Healthy"),
        ("whois_status", "WhoisStatus", "Enabled"),
    ):
        missing = domains.filter(**{f"{field}__isnull": True})
        if missing.exists():
            statuses = apps.get_model("shepherd", model).objects.using(schema_editor.connection.alias)
            status, _ = statuses.get_or_create(**{field: label})
            missing.update(**{f"{field}_id": status.pk})


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0055_canonicalize_domain_names")]

    operations = [migrations.RunPython(backfill_domain_statuses, migrations.RunPython.noop)]
