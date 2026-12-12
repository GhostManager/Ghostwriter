from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0059_domain_registrar_locked")]
    operations = [
        migrations.AddField(
            model_name="domain",
            name="virustotal_review_revision",
            field=models.PositiveBigIntegerField(default=0, db_default=0, editable=False),
        ),
    ]
