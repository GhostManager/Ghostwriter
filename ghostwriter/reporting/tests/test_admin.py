from django.test import TestCase
from django.urls import reverse

from ghostwriter.factories import AdminFactory, EvidenceFactory


class EvidenceAdminTests(TestCase):
    def test_report_is_editable_only_for_new_evidence(self):
        self.client.force_login(AdminFactory())
        evidence = EvidenceFactory()

        add_response = self.client.get(reverse("admin:reporting_evidence_add"))
        change_response = self.client.get(reverse("admin:reporting_evidence_change", args=[evidence.pk]))

        self.assertEqual(add_response.status_code, 200)
        self.assertEqual(change_response.status_code, 200)
        self.assertIn("report", add_response.context["adminform"].form.fields)
        self.assertNotIn("report", change_response.context["adminform"].form.fields)
