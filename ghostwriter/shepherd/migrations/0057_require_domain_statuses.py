import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0056_backfill_domain_statuses")]

    operations = [
        migrations.AlterField(
            model_name="domain",
            name="whois_status",
            field=models.ForeignKey(
                to="shepherd.whoisstatus",
                on_delete=django.db.models.deletion.PROTECT,
                default=1,
                help_text="The domain's WHOIS privacy status - you want this to be Enabled with your registrar",
            ),
        ),
        migrations.AlterField(
            model_name="domain",
            name="health_status",
            field=models.ForeignKey(
                to="shepherd.healthstatus",
                on_delete=django.db.models.deletion.PROTECT,
                default=1,
                help_text="The domain's current health status - set to Healthy if you are not sure and assumed the domain is ready to be used",
            ),
        ),
        migrations.AlterField(
            model_name="domain",
            name="domain_status",
            field=models.ForeignKey(
                to="shepherd.domainstatus",
                on_delete=django.db.models.deletion.PROTECT,
                default=1,
                help_text="The domain's current status - set to Available in most cases, or set to Reserved if it should not be used yet",
            ),
        ),
    ]
