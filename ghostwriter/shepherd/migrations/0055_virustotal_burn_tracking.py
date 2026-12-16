"""Add the VirusTotal burn flag and recognize legacy automatic burns."""

import re

from django.db import migrations, models


SCANNER_SUMMARY = re.compile(r"\d+ VirusTotal scanner\(s\)(?: \(.+\))? flagged the domain as malicious[.:]")
SCANNER_DETAIL = re.compile(r".+ \(.+\)")
AUTOMATED_REASON = re.compile(
    r"Domain is tagged with `DGA` for domain generation algorithm, and likely flagged for malware\."
    r"|.+ has assigned the domain an undesirable category: .+\."
    r"|There are \d+ VirusTotal community votes flagging the the domain as malicious\."
)


def is_virustotal_explanation(explanation):
    """Recognize recorded automatic reasons and their per-scanner detail lines."""
    in_scanner_details = False
    for line in explanation.rstrip("\n").splitlines():
        if SCANNER_SUMMARY.fullmatch(line):
            in_scanner_details = line.endswith(":")
        elif AUTOMATED_REASON.fullmatch(line):
            in_scanner_details = False
        elif not in_scanner_details or not SCANNER_DETAIL.fullmatch(line):
            return False
    return bool(explanation.strip())


def backfill_virustotal_burns(apps, schema_editor):
    domain_model = apps.get_model("shepherd", "Domain")
    domains = domain_model.objects.using(schema_editor.connection.alias)
    candidates = domains.filter(health_status__health_status="Burned", last_health_check__isnull=False).exclude(
        domain_status__domain_status="Burned"
    )
    for domain_id, explanation in candidates.values_list("pk", "burned_explanation").iterator():
        if is_virustotal_explanation(explanation):
            domains.filter(pk=domain_id).update(virustotal_burned=True)


# GraphQL and other direct database writes also clear the flag when changing
# health or setting the inventory status to Burned.
CREATE_TRIGGER = """
CREATE FUNCTION shepherd_clear_domain_virustotal_burn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.virustotal_burned AND NEW.virustotal_burned AND (
        NEW.health_status_id IS DISTINCT FROM OLD.health_status_id
        OR (
            NEW.domain_status_id IS DISTINCT FROM OLD.domain_status_id
            AND EXISTS (
                SELECT 1 FROM shepherd_domainstatus
                WHERE id = NEW.domain_status_id AND domain_status = 'Burned'
            )
        )
    ) THEN
        NEW.virustotal_burned := FALSE;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER shepherd_domain_clear_virustotal_burn
BEFORE UPDATE OF health_status_id, domain_status_id ON shepherd_domain
FOR EACH ROW EXECUTE FUNCTION shepherd_clear_domain_virustotal_burn();
"""


class Migration(migrations.Migration):
    replaces = [
        ("shepherd", "0055_domain_virustotal_burn_explanation"),
        ("shepherd", "0056_domain_virustotal_burned"),
    ]
    dependencies = [("shepherd", "0054_domain_virustotal_tags")]

    operations = [
        migrations.AddField(
            model_name="domain",
            name="virustotal_burned",
            field=models.BooleanField(default=False, db_default=False, editable=False),
        ),
        migrations.RunPython(backfill_virustotal_burns, migrations.RunPython.noop),
        migrations.RunSQL(
            CREATE_TRIGGER,
            reverse_sql=(
                "DROP TRIGGER shepherd_domain_clear_virustotal_burn ON shepherd_domain;"
                "DROP FUNCTION shepherd_clear_domain_virustotal_burn();"
            ),
        ),
    ]
