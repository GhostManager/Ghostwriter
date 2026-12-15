"""Store each domain under its canonical IDNA name."""

import re

from django.db import migrations, models

import idna


def canonicalize_names(apps, schema_editor):
    Domain = apps.get_model("shepherd", "Domain")
    connection = schema_editor.connection
    domains = Domain.objects.using(connection.alias)
    table = schema_editor.quote_name(Domain._meta.db_table)
    # Block writes until the backfill and constraint are committed together.
    with connection.cursor() as cursor:
        cursor.execute(f"LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE")

    seen = {}
    changes = []
    problems = []
    for pk, name in domains.order_by("pk").values_list("pk", "name").iterator():
        try:
            canonical = idna.encode(name, uts46=True, std3_rules=True).decode("ascii").lower().removesuffix(".")
        except idna.IDNAError:
            problems.append(f"Domain {pk} ({name!r}) is invalid")
            continue
        if not re.fullmatch(r"[a-z0-9-]+([.][a-z0-9-]+)+", canonical):
            problems.append(f"Domain {pk} ({name!r}) is invalid")
            continue
        if canonical in seen:
            first_pk, first_name = seen[canonical]
            problems.append(
                f"Domains {first_pk} ({first_name!r}) and {pk} ({name!r}) both map to {canonical!r}"
            )
        else:
            seen[canonical] = (pk, name)
        if canonical != name:
            changes.append(Domain(pk=pk, name=canonical))

    if problems:
        raise RuntimeError(
            "Cannot canonicalize domain names. Resolve the following records and reconcile any "
            "checkout histories and other related data before retrying the migration. "
            "No domains were changed.\n" + "\n".join(problems)
        )

    domains.bulk_update(changes, ["name"], batch_size=500)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    dependencies = [("shepherd", "0054_allow_unicode_domain_names")]

    operations = [
        migrations.RunPython(canonicalize_names, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="domain",
            constraint=models.CheckConstraint(
                condition=models.Q(name__regex=r"^[a-z0-9-]+([.][a-z0-9-]+)+$"),
                name="shepherd_domain_canonical_name",
            ),
        ),
    ]
