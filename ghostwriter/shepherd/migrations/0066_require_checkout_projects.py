from django.db import migrations, models


def check_existing_projects(apps, schema_editor):
    missing = []
    for name in ("History", "ServerHistory"):
        model = apps.get_model("shepherd", name)
        rows = model.objects.using(schema_editor.connection.alias).filter(project_id__isnull=True)
        ids = list(rows.order_by("pk").values_list("pk", flat=True)[:10])
        if ids:
            missing.append(f"{name}: {rows.count()} missing (sample IDs: {ids})")
    if missing:
        raise RuntimeError(
            "Assign the correct project to each projectless checkout and rerun migrate. " + "; ".join(missing)
        )


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0065_protect_checked_out_server_status")]
    operations = [
        migrations.RunPython(check_existing_projects, migrations.RunPython.noop),
        *[
            migrations.AlterField(
                model_name=name,
                name="project",
                field=models.ForeignKey(
                    to="rolodex.project",
                    on_delete=models.CASCADE,
                    help_text="Select the project associated with the checkout - this field will populate after you select a client above",
                ),
            )
            for name in ("history", "serverhistory")
        ],
    ]
