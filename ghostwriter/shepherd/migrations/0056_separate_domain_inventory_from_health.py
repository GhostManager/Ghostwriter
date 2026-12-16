"""Retire inventory statuses that represented registration or health."""

from datetime import date

from django.db import migrations
from django.db.models import OuterRef, Subquery


def migrate_inventory_statuses(apps, schema_editor):
    alias = schema_editor.connection.alias
    domains = apps.get_model("shepherd", "Domain").objects.using(alias)
    statuses = apps.get_model("shepherd", "DomainStatus").objects.using(alias)
    history = apps.get_model("shepherd", "History").objects.using(alias)
    domains.filter(expiration__lt=date.today(), auto_renew=False, expired=False).update(expired=True)
    legacy = statuses.filter(domain_status__in=("Burned", "Expired"))
    legacy_ids = list(legacy.values_list("pk", flat=True))
    if not legacy_ids:
        return

    domains.filter(domain_status__domain_status="Expired", expired=False).update(expired=True)

    reserved, _ = statuses.get_or_create(domain_status="Reserved")
    unavailable, _ = statuses.get_or_create(domain_status="Unavailable")
    latest_checkout = history.filter(domain_id=OuterRef("pk")).order_by("-pk").values("end_date")[:1]
    legacy_domains = domains.filter(domain_status_id__in=legacy_ids)
    legacy_domains.alias(checkout_end=Subquery(latest_checkout)).filter(checkout_end__gte=date.today()).update(
        domain_status=unavailable
    )
    legacy_domains.update(domain_status=reserved)
    legacy.delete()


REPLACE_CLEAR_BURN_FUNCTION = """
CREATE OR REPLACE FUNCTION shepherd_clear_domain_virustotal_burn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.virustotal_burned AND NEW.health_status_id IS DISTINCT FROM OLD.health_status_id THEN
        NEW.virustotal_burned := FALSE;
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER shepherd_domain_clear_virustotal_burn ON shepherd_domain;
CREATE TRIGGER shepherd_domain_clear_virustotal_burn
BEFORE UPDATE OF health_status_id ON shepherd_domain
FOR EACH ROW EXECUTE FUNCTION shepherd_clear_domain_virustotal_burn();
"""


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0055_virustotal_burn_tracking")]

    operations = [
        migrations.RunSQL(REPLACE_CLEAR_BURN_FUNCTION, reverse_sql=migrations.RunSQL.noop),
        migrations.RunPython(migrate_inventory_statuses),
    ]
