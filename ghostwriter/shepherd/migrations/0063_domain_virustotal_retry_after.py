from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0062_guard_latest_domain_checkout")]
    operations = [
        migrations.AddField(
            model_name="domain",
            name="virustotal_retry_after",
            field=models.DateField(editable=False, null=True),
        ),
    ]
