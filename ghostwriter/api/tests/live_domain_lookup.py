"""Run against a local dev stack with: python manage.py shell < ghostwriter/api/tests/live_domain_lookup.py"""

import os
import unittest
from datetime import date
from uuid import uuid4

import requests
from django.contrib.auth import get_user_model

from ghostwriter.api.models import ServicePrincipal, ServiceToken, ServiceTokenPreset, UserSession
from ghostwriter.rolodex.models import Project
from ghostwriter.shepherd.models import ActivityType, Domain, History


class LiveDomainLookupTests(unittest.TestCase):
    def test_save_domain_through_hasura(self):
        suffix = f"{uuid4().hex}.example"
        user = get_user_model().objects.create_user(username=suffix, role="user")
        self.addCleanup(user.delete)
        session, _, token = UserSession.objects.create_token(user)
        self.addCleanup(session.delete)
        names = Domain.objects.filter(name__endswith="." + suffix)
        self.addCleanup(names.delete)
        host = os.environ.get("HASURA_GRAPHQL_SERVER_HOSTNAME", "graphql_engine")

        def query(document, variables):
            response = requests.post(
                f"http://{host}:8080/v1/graphql", headers={"Authorization": f"Bearer {token}"},
                json={"query": document, "variables": variables}, timeout=20,
            )
            response.raise_for_status()
            return response.json()

        def save(name, pk=None):
            fields = {"name": name}
            if pk is None:
                fields.update(creation="2026-01-01", expiration="2027-01-01")
            return query(
                "mutation($d:DomainWriteInput!, $id:Int){saveDomain(domain:$d,domainId:$id){id name}}",
                {"d": fields, "id": pk},
            )

        schema = query("{__schema{mutationType{fields{name}}}}", {})
        mutations = {field["name"] for field in schema["data"]["__schema"]["mutationType"]["fields"]}
        self.assertIn("saveDomain", mutations)
        self.assertTrue(mutations.isdisjoint({"update_domain", "update_domain_by_pk", "update_domain_many"}))

        rejected = query(
            "mutation($d:DomainWriteInput!){saveDomain(domain:$d){id}}",
            {"d": {"name": "rejected." + suffix, "vtPermalink": "https://example.com"}},
        )
        self.assertEqual(rejected["errors"][0]["extensions"]["code"], "validation-failed")
        self.assertIn("vtPermalink", rejected["errors"][0]["message"])
        self.assertFalse(names.exists())

        canonical = "xn--bcher-kva." + suffix
        created = save("BÜCHER." + suffix + ".")
        self.assertNotIn("errors", created)
        row = created["data"]["saveDomain"]
        self.assertEqual(row["name"], canonical)
        self.assertEqual(save(canonical.upper(), row["id"]), created)
        other = save("other." + suffix)["data"]["saveDomain"]
        for duplicate in (save(canonical), save("bücher." + suffix, other["id"])):
            self.assertEqual(duplicate["errors"][0]["extensions"]["code"], "InvalidDomain")
        rows_query = "query($ids:[bigint!]!){domain(where:{id:{_in:$ids}},order_by:{id:asc}){id name}}"
        ids = {"ids": [row["id"], other["id"]]}
        self.assertEqual(query(rows_query, ids), {"data": {"domain": [row, other]}})
        renamed = {"id": row["id"], "name": "xn--bcher-kva.new." + suffix}
        self.assertEqual(save("bücher.NEW." + suffix, row["id"]), {"data": {"saveDomain": renamed}})
        self.assertEqual(query(rows_query, ids), {"data": {"domain": [renamed, other]}})

    def test_exact_lookup_under_project_read_scope(self):
        project = Project.objects.filter(operator__is_active=True).first()
        self.assertIsNotNone(project, "Seed a development project with an active operator first")
        suffix = f"{uuid4().hex}.example"
        principal = ServicePrincipal.objects.create(name=suffix, created_by=project.operator)
        self.addCleanup(principal.delete)
        token_obj, token = ServiceToken.objects.create_token(
            name=suffix, created_by=project.operator, service_principal=principal,
            permissions=ServiceToken.build_permissions_for_preset(ServiceTokenPreset.PROJECT_READ, project_id=project.pk),
        )
        self.addCleanup(token_obj.delete)
        visible, hidden = [
            Domain.objects.create(name=f"{label}.{suffix}", creation=date.today(), expiration=date.today())
            for label in ("xn--bcher-kva", "private")
        ]
        self.addCleanup(visible.delete)
        self.addCleanup(hidden.delete)
        checkout = History.objects.create(domain=visible, project=project, client=project.client, operator=project.operator,
                                          activity_type=ActivityType.objects.first(), start_date=date.today(), end_date=date.today())
        self.addCleanup(checkout.delete)
        host = os.environ.get("HASURA_GRAPHQL_SERVER_HOSTNAME", "graphql_engine")
        for spelling, expected in (
            ("bücher." + suffix, {"id": visible.pk, "name": visible.name}),
            (visible.name.upper() + ".", {"id": visible.pk, "name": visible.name}),
            (hidden.name, None),
            ("missing." + suffix, None),
        ):
            with self.subTest(spelling=spelling):
                response = requests.post(
                    f"http://{host}:8080/v1/graphql", headers={"Authorization": f"Bearer {token}"},
                    json={"query": "query($n:String!){domainByName(name:$n){id name}}", "variables": {"n": spelling}},
                    timeout=20,
                )
                self.assertEqual(response.json(), {"data": {"domainByName": expected}})


suite = unittest.defaultTestLoader.loadTestsFromTestCase(LiveDomainLookupTests)
if not unittest.TextTestRunner().run(suite).wasSuccessful():
    raise SystemExit(1)
