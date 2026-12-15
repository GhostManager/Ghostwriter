"""Tests for Shepherd background tasks."""

# Standard Libraries
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

# Django Imports
from django.test import SimpleTestCase, TestCase

# Ghostwriter Libraries
from ghostwriter.factories import (
    DomainFactory,
    DomainStatusFactory,
    HealthStatusFactory,
    SlackConfigurationFactory,
    VirusTotalConfigurationFactory,
)
from ghostwriter.modules.review import DomainReview, VirusTotalRequestError
from ghostwriter.shepherd.tasks import check_domains, namecheap_reset_dns


class NamecheapResetDNSTests(SimpleTestCase):
    @patch("ghostwriter.shepherd.tasks.requests.Session")
    def test_sends_registered_domain_labels(self, mock_session):
        config = Mock(api_username="api-user", api_key="test-key", username="user", client_ip="192.0.2.1")
        request = mock_session.return_value.get
        request.return_value = Mock(
            ok=True,
            content=(
                b'<ApiResponse Status="OK"><CommandResponse>'
                b'<DomainDNSSetHostsResult IsSuccess="true"/>'
                b'</CommandResponse></ApiResponse>'
            ),
        )

        for name, label, suffix in (
            ("example.co.uk", "example", "co.uk"),
            ("xn--bcher-kva.example", "xn--bcher-kva", "example"),
            ("xn--bcher-kva.co.uk", "xn--bcher-kva", "co.uk"),
        ):
            with self.subTest(name=name):
                request.reset_mock()
                result = namecheap_reset_dns(config, SimpleNamespace(name=name))

                self.assertEqual(result, {"result": "reset", "error": ""})
                request.assert_called_once()
                params = parse_qs(urlsplit(request.call_args.args[0]).query)
                self.assertEqual(params["Command"], ["namecheap.domains.dns.setHosts"])
                self.assertEqual(params["SLD"], [label])
                self.assertEqual(params["TLD"], [suffix])


class DomainHealthTaskTests(TestCase):
    """Regression tests for VirusTotal-backed health updates."""

    def setUp(self):
        DomainStatusFactory(domain_status="Expired")
        healthy_status = HealthStatusFactory(health_status="Healthy")
        HealthStatusFactory(health_status="Burned")
        domain_status = DomainStatusFactory(domain_status="Available")
        self.domain = DomainFactory(
            name="app.example.com",
            domain_status=domain_status,
            health_status=healthy_status,
            categorization={"Existing source": "Existing category"},
        )
        VirusTotalConfigurationFactory(enable=True, sleep_time=0)
        SlackConfigurationFactory(enable=False)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_rejected_virustotal_request_fails_without_updating_domain(self, mock_get):
        mock_get.return_value = Mock(ok=False, status_code=401)
        original_categories = self.domain.categorization.copy()
        original_health_check = self.domain.last_health_check

        with self.assertRaisesRegex(VirusTotalRequestError, r"HTTP 401"):
            check_domains()

        self.domain.refresh_from_db()
        self.assertEqual(self.domain.categorization, original_categories)
        self.assertEqual(self.domain.last_health_check, original_health_check)

    @patch("ghostwriter.modules.review.sleep")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_missing_report_preserves_domain_and_continues_batch(self, mock_get, mock_sleep):
        self.domain.last_health_check = self.domain.creation
        self.domain.burned_explanation = "Previous health check explanation"
        self.domain.save(update_fields=["last_health_check", "burned_explanation"])

        other_domain = DomainFactory(
            name="example.com",
            domain_status=self.domain.domain_status,
            health_status=self.domain.health_status,
        )
        original_categories = self.domain.categorization.copy()
        original_health_check = self.domain.last_health_check
        original_health_status = self.domain.health_status_id
        original_explanation = self.domain.burned_explanation
        categories = {"Test vendor": "Business"}

        available_report = Mock(
            ok=True, json=Mock(return_value={"data": {"attributes": {"categories": categories}}})
        )
        for body, parse_json in (
            ("NotFoundError", Mock(return_value={"error": {"code": "NotFoundError"}})),
            ("other JSON", Mock(return_value={"error": {"code": "OtherError"}})),
            ("non-JSON", Mock(side_effect=ValueError("Not JSON"))),
        ):
            with self.subTest(body=body):
                mock_get.reset_mock()
                mock_sleep.reset_mock()
                missing_report = Mock(ok=False, status_code=404, json=parse_json)
                mock_get.side_effect = [missing_report, available_report]

                results = check_domains()

                self.domain.refresh_from_db()
                other_domain.refresh_from_db()
                self.assertEqual(self.domain.categorization, original_categories)
                self.assertEqual(self.domain.last_health_check, original_health_check)
                self.assertEqual(self.domain.health_status_id, original_health_status)
                self.assertEqual(self.domain.burned_explanation, original_explanation)
                self.assertEqual(results[self.domain.pk]["change"], "error")
                self.assertIn("HTTP 404", results["errors"][self.domain.name])
                self.assertEqual(results[other_domain.pk]["vt_results"]["categories"], categories)
                self.assertEqual(other_domain.categorization, categories)
                self.assertIsNotNone(other_domain.last_health_check)
                self.assertNotIn(other_domain.name, results["errors"])
                self.assertEqual(mock_get.call_count, 2)
                self.assertEqual(mock_sleep.call_count, 2)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_other_api_errors_remain_failures(self, mock_get):
        for status_code, guidance in ((403, "permissions"), (429, "quota"), (503, "HTTP 503")):
            with self.subTest(status_code=status_code):
                mock_get.return_value = Mock(ok=False, status_code=status_code)
                with self.assertRaisesRegex(VirusTotalRequestError, guidance):
                    check_domains(self.domain.pk)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_subdomain_relationship_404_is_not_a_missing_domain_report(self, mock_get):
        mock_get.return_value = Mock(
            ok=False,
            status_code=404,
            json=Mock(return_value={"error": {"code": "NotFoundError"}}),
        )
        review = DomainReview([self.domain])

        with self.assertRaisesRegex(VirusTotalRequestError, r"HTTP 404"):
            review.get_domain_report(self.domain.name, subdomains=True)
