from django.db import migrations, models


def check_existing_dates(apps, schema_editor):
    for name in ("History", "ServerHistory"):
        model = apps.get_model("shepherd", name)
        invalid = model.objects.using(schema_editor.connection.alias).filter(start_date__gt=models.F("end_date"))
        ids = list(invalid.order_by("pk").values_list("pk", flat=True)[:10])
        if ids:
            raise RuntimeError(f"Correct inverted dates for {name} checkouts and rerun migrate. Sample IDs: {ids}")


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0066_require_checkout_projects")]
    operations = [
        migrations.RunPython(check_existing_dates, migrations.RunPython.noop),
        migrations.RunSQL(
            "CREATE UNIQUE INDEX rolodex_project_id_client_key ON rolodex_project (id, client_id)",
            "DROP INDEX rolodex_project_id_client_key",
        ),
    ]
    for model in ("history", "serverhistory"):
        operations.extend([
            migrations.AddConstraint(
                model_name=model,
                constraint=models.CheckConstraint(
                    condition=models.Q(start_date__lte=models.F("end_date")),
                    name=f"shepherd_{model}_ordered_dates",
                ),
            ),
            migrations.RunSQL(
                f"""
                UPDATE shepherd_{model} AS checkout SET client_id = project.client_id
                FROM rolodex_project AS project
                WHERE checkout.project_id = project.id AND checkout.client_id <> project.client_id;
                SET CONSTRAINTS ALL IMMEDIATE;
                ALTER TABLE shepherd_{model} ADD CONSTRAINT shepherd_{model}_project_client_fk
                    FOREIGN KEY (project_id, client_id) REFERENCES rolodex_project (id, client_id)
                    ON UPDATE CASCADE;
                """,
                f"ALTER TABLE shepherd_{model} DROP CONSTRAINT shepherd_{model}_project_client_fk",
            ),
        ])
