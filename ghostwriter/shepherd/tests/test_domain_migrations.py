from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from ghostwriter.factories import DomainFactory, HistoryFactory


class CanonicalDomainMigrationTests(TransactionTestCase):
    before = ("shepherd", "0054_allow_unicode_domain_names")
    after = ("shepherd", "0055_canonicalize_domain_names")

    def setUp(self):
        self.addCleanup(self.restore_schema)
        executor = MigrationExecutor(connection)
        executor.migrate([self.before])
        apps = executor.loader.project_state([self.before]).apps
        self.domains = apps.get_model("shepherd", "Domain").objects
        self.histories = apps.get_model("shepherd", "History").objects
        self.original_names = {}

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        if self.after not in executor.loader.applied_migrations:
            for pk, original_name in getattr(self, "original_names", {}).items():
                self.domains.filter(pk=pk).update(name=original_name)
            executor.migrate([self.after])

    def legacy_domain(self, name):
        domain = DomainFactory()
        self.original_names[domain.pk] = domain.name
        self.domains.filter(pk=domain.pk).update(name=name)
        HistoryFactory(domain=domain)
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
