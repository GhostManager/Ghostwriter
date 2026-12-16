from datetime import date, timedelta
from unittest.mock import patch

from django.db import IntegrityError, connection, migrations, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from ghostwriter.factories import DomainStatusFactory, HealthStatusFactory, HistoryFactory, WhoisStatusFactory


def migrate_to_legacy_schema(executor, target):
    # The test database needs the old schema, but has no released inventory data to restore.
    inventory = executor.loader.graph.nodes["shepherd", "0056_separate_domain_inventory_from_health"]
    data_migration = next(operation for operation in inventory.operations if isinstance(operation, migrations.RunPython))
    with patch.object(data_migration, "reverse_code", migrations.RunPython.noop):
        executor.migrate([target])


def create_legacy_domain(domains, name):
    return domains.create(
        name=name,
        creation=date.today(),
        expiration=date.today() + timedelta(days=365),
        domain_status_id=DomainStatusFactory().pk,
        health_status_id=HealthStatusFactory().pk,
        whois_status_id=WhoisStatusFactory().pk,
    )


class CanonicalDomainMigrationTests(TransactionTestCase):
    before = ("shepherd", "0054_allow_unicode_domain_names")
    after = ("shepherd", "0055_canonicalize_domain_names")

    def setUp(self):
        self.addCleanup(self.restore_schema)
        executor = MigrationExecutor(connection)
        migrate_to_legacy_schema(executor, self.before)
        apps = executor.loader.project_state([self.before]).apps
        self.domains = apps.get_model("shepherd", "Domain").objects
        self.histories = apps.get_model("shepherd", "History").objects
        self.original_names = {}

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        if self.after not in executor.loader.applied_migrations:
            for pk, original_name in getattr(self, "original_names", {}).items():
                self.domains.filter(pk=pk).update(name=original_name)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def legacy_domain(self, name):
        domain = create_legacy_domain(self.domains, name)
        self.original_names[domain.pk] = f"legacy-{domain.pk}.example"
        HistoryFactory(domain=None, domain_id=domain.pk)
        return domain.pk

    def test_canonicalizes_unicode_and_preserves_checkout_histories(self):
        pk = self.legacy_domain("bücher.example")
        before = list(self.histories.filter(domain_id=pk).values())
        self.assertEqual(len(before), 1)

        MigrationExecutor(connection).migrate([self.after])

        self.assertEqual(self.domains.get(pk=pk).name, "xn--bcher-kva.example")
        self.assertEqual(list(self.histories.filter(domain_id=pk).values()), before)

    def test_collision_leaves_domains_and_checkout_histories_untouched(self):
        pks = [
            self.legacy_domain("café.example"),
            self.legacy_domain("bücher.example"),
            self.legacy_domain("xn--bcher-kva.example"),
        ]
        domains = self.domains.filter(pk__in=pks).order_by("pk")
        histories = self.histories.filter(domain_id__in=pks).order_by("pk")
        domain_rows = list(domains.values())
        history_rows = list(histories.values())
        self.assertEqual(len(history_rows), 3)

        with self.assertRaisesRegex(RuntimeError, "both map to 'xn--bcher-kva.example'"):
            MigrationExecutor(connection).migrate([self.after])

        self.assertEqual(list(domains.values()), domain_rows)
        self.assertEqual(list(histories.values()), history_rows)
        self.assertNotIn(self.after, MigrationExecutor(connection).loader.applied_migrations)


class RequiredDomainStatusesMigrationTests(TransactionTestCase):
    before = ("shepherd", "0055_canonicalize_domain_names")
    after = ("shepherd", "0057_require_domain_statuses")

    def test_fills_only_null_statuses_and_prevents_clearing_them(self):
        executor = MigrationExecutor(connection)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes()))
        migrate_to_legacy_schema(executor, self.before)
        apps = executor.loader.project_state([self.before]).apps
        domains = apps.get_model("shepherd", "Domain").objects
        defaults = {}
        for model, field, label in (
            ("DomainStatus", "domain_status", "Available"),
            ("HealthStatus", "health_status", "Healthy"),
            ("WhoisStatus", "whois_status", "Enabled"),
        ):
            status, _ = apps.get_model("shepherd", model).objects.get_or_create(**{field: label})
            defaults[f"{field}_id"] = status.pk

        missing = create_legacy_domain(domains, "missing-status.example")
        existing = create_legacy_domain(domains, "existing-status.example")
        retained = {field: getattr(existing, field) for field in defaults}
        domains.filter(pk=missing.pk).update(**dict.fromkeys(defaults))

        MigrationExecutor(connection).migrate([self.after])

        self.assertEqual(domains.filter(pk=missing.pk).values(*defaults).get(), defaults)
        self.assertEqual(domains.filter(pk=existing.pk).values(*defaults).get(), retained)
        for field in defaults:
            with self.subTest(field=field), self.assertRaises(IntegrityError), transaction.atomic():
                domains.filter(pk=missing.pk).update(**{field: None})
