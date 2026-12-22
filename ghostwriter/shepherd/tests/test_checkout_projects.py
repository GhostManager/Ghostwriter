"""Upgrade and permission checks for checkout records created before projects were required."""

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.urls import reverse

from ghostwriter.api.models import UserSession
from ghostwriter.factories import (
    DomainFactory, DomainStatusFactory, HistoryFactory, ProjectFactory, ServerHistoryFactory,
    ServerStatusFactory, StaticServerFactory, UserFactory,
)


class RequiredCheckoutProjectsTests(TransactionTestCase):
    def test_legacy_checkouts_are_denied_and_must_be_repaired_before_upgrade(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        executor.migrate([("shepherd", "0065_protect_checked_out_server_status")])
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))

        project = ProjectFactory()
        user = UserFactory()
        self.client.force_login(user)
        _, _, token = UserSession.objects.create_token(user)
        domain = DomainFactory(domain_status=DomainStatusFactory(domain_status="Unavailable"))
        server = StaticServerFactory(server_status=ServerStatusFactory(server_status="Unavailable"))
        cases = (
            (HistoryFactory, "domains", "history", "domain", domain),
            (ServerHistoryFactory, "servers", "server_history", "server", server),
        )
        rows = []
        for factory, context_key, prefix, asset, inventory in cases:
            checkout = factory(operator=user, client=project.client, project=None, **{asset: inventory})
            records = type(checkout).objects.filter(pk=checkout.pk)
            rows.append(records)
            self.addCleanup(records.update, project_id=project.pk)
            with self.subTest(asset=asset):
                for action in ("update", "delete"):
                    url = reverse(f"shepherd:{prefix}_{action}", args=[checkout.pk])
                    for request in (self.client.get, self.client.post):
                        self.assertRedirects(request(url), reverse("home:dashboard"), fetch_redirect_response=False)
                release = reverse(f"shepherd:ajax_{asset}_release", args=[checkout.pk])
                self.assertEqual(self.client.post(release).status_code, 403)
                page = self.client.get(reverse("shepherd:user_assets"))
                self.assertNotIn(checkout, page.context[context_key])
                response = self.client.post(
                    reverse(f"api:graphql_{asset}_checkout_delete"),
                    {"input": {"checkoutId": checkout.pk}},
                    content_type="application/json",
                    HTTP_HASURA_ACTION_SECRET=settings.HASURA_ACTION_SECRET,
                    HTTP_AUTHORIZATION=f"Bearer {token}",
                )
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), {"message": "Unauthorized access", "extensions": {"code": "Unauthorized"}})
                self.assertTrue(records.filter(project_id__isnull=True).exists())

        with self.assertRaisesRegex(RuntimeError, "History: 1 missing.*ServerHistory: 1 missing"):
            MigrationExecutor(connection).migrate(latest)
        for records in rows:
            self.assertEqual(records.update(project_id=project.pk), 1)
        MigrationExecutor(connection).migrate(latest)

        for records in rows:
            with self.subTest(model=records.model.__name__):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    records.update(project_id=None)
                self.assertTrue(records.filter(project=project).exists())
