"""Checkout integrity, upgrade, and permission regression tests."""

from datetime import date, timedelta

from django.conf import settings
from django.contrib import admin
from django.forms import modelform_factory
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


class CheckoutIntegrityTests(TransactionTestCase):
    def test_last_day_extension_updates_only_still_reserved_assets(self):
        today = date.today()
        project = ProjectFactory(end_date=today)
        other = ProjectFactory()
        active = []
        historical = []
        for factory, asset_field, make_asset, make_status in (
            (HistoryFactory, "domain", DomainFactory, DomainStatusFactory),
            (ServerHistoryFactory, "server", StaticServerFactory, ServerStatusFactory),
        ):
            status_field = f"{asset_field}_status"
            unavailable = make_status(**{status_field: "Unavailable"})
            available = make_status(**{status_field: "Available"})
            for state in ("active", "released", "reassigned"):
                asset = make_asset(**{status_field: available if state == "released" else unavailable})
                row = factory(project=project, end_date=today, **{asset_field: asset})
                if state == "reassigned":
                    factory(project=other, **{asset_field: asset})
                if state == "active":
                    active.append(row)
                else:
                    historical.append(row)

        project.end_date = today + timedelta(days=5)
        project.save()
        for row in active:
            row.refresh_from_db()
            self.assertEqual(row.end_date, project.end_date)
        for row in historical:
            row.refresh_from_db()
            self.assertEqual(row.end_date, today)

    def test_project_shortening_keeps_short_checkouts_inside_new_schedule(self):
        today = date.today()
        project = ProjectFactory(start_date=today, end_date=today + timedelta(days=30))
        start = today + timedelta(days=5)
        rows = [
            factory(project=project, start_date=start, end_date=start + timedelta(days=1))
            for factory in (HistoryFactory, ServerHistoryFactory)
        ]
        project.end_date = today + timedelta(days=10)
        project.save()
        for row in rows:
            row.refresh_from_db()
            self.assertEqual((row.start_date, row.end_date), (start, start))

    def test_direct_updates_enforce_dates_and_project_client(self):
        other = ProjectFactory()
        project = ProjectFactory()
        for factory in (HistoryFactory, ServerHistoryFactory):
            row = factory(project=project)
            records = type(row).objects.filter(pk=row.pk)
            for edit in (
                {"end_date": row.start_date - timedelta(days=1)},
                {"start_date": row.end_date + timedelta(days=1)},
                {"client": other.client},
                {"project": other},
            ):
                with self.subTest(factory=factory, edit=edit), self.assertRaises(IntegrityError), transaction.atomic():
                    records.update(**edit)
            records.update(start_date=row.end_date, project=other, client=other.client)

        type(other).objects.filter(pk=other.pk).update(client=project.client)
        for factory in (HistoryFactory, ServerHistoryFactory):
            self.assertTrue(factory._meta.model.objects.filter(project=other, client=project.client).exists())

    def test_admin_forms_report_mismatched_client(self):
        project = ProjectFactory()
        other = ProjectFactory()
        for factory in (HistoryFactory, ServerHistoryFactory):
            model = factory._meta.model
            form_class = modelform_factory(
                model, form=admin.site.get_model_admin(model).form, fields=("project", "client")
            )
            form = form_class(data={"project": project.pk, "client": other.client_id})
            self.assertEqual(set(form.errors), {"client"})

    def test_upgrade_repairs_clients_after_invalid_dates_are_corrected(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        executor.migrate([("shepherd", "0066_require_checkout_projects")])
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        project = ProjectFactory()
        other = ProjectFactory()
        for factory in (HistoryFactory, ServerHistoryFactory):
            row = factory(project=project, client=other.client)
            records = type(row).objects.filter(pk=row.pk)
            self.addCleanup(records.update, end_date=row.end_date)
            records.update(end_date=row.start_date - timedelta(days=1))
            with self.assertRaisesRegex(RuntimeError, f"{type(row).__name__} checkouts"):
                MigrationExecutor(connection).migrate(latest)
            records.update(end_date=row.end_date)
        MigrationExecutor(connection).migrate(latest)
        for factory in (HistoryFactory, ServerHistoryFactory):
            self.assertTrue(factory._meta.model.objects.filter(project=project, client=project.client).exists())
