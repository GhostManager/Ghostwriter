"""Tests for Shepherd background tasks."""

# Standard Libraries
from types import SimpleNamespace
from unittest.mock import Mock, patch

# Django Imports
from django.test import SimpleTestCase, TestCase

# Ghostwriter Libraries
from ghostwriter.factories import (
    DomainFactory,
    DomainStatusFactory,
    HealthStatusFactory,
    HistoryFactory,
    NamecheapConfigurationFactory,
    SlackConfigurationFactory,
    VirusTotalConfigurationFactory,
    WhoisStatusFactory,
)
from ghostwriter.modules.review import DomainReview, VirusTotalRequestError
from ghostwriter.shepherd.tasks import check_domains, fetch_namecheap_domains, namecheap_reset_dns


class NamecheapSyncTests(TestCase):
    @patch("ghostwriter.shepherd.tasks.requests.Session")
    def test_equivalent_inventory_names_update_existing_domain(self, mock_session):
        NamecheapConfigurationFactory()
        status = DomainStatusFactory(domain_status="Available")
        DomainStatusFactory(domain_status="Expired")
        DomainStatusFactory(domain_status="Burned")
        HealthStatusFactory(health_status="Burned")
        whois = WhoisStatusFactory(whois_status="Enabled")
        domain = DomainFactory(
            name="xn--bcher-kva.example", registrar="Namecheap", domain_status=status, whois_status=whois
        )
        checkout = HistoryFactory(domain=domain)

        for spelling in ("bücher.example", "XN--BCHER-KVA.EXAMPLE.", "xn--bcher-kva.example"):
            with self.subTest(spelling=spelling):
                mock_session.return_value.get.return_value = Mock(
                    ok=True,
                    content=f"""
                        <ApiResponse Status="OK"><CommandResponse><Paging>
                          <TotalItems>1</TotalItems><PageSize>100</PageSize>
                        </Paging><DomainGetListResult>
                          <Domain Name="{spelling}" IsExpired="false" WhoisGuard="Enabled"
                                  IsLocked="false" AutoRenew="true" Created="01/01/2025" Expires="01/01/2030"/>
                        </DomainGetListResult></CommandResponse></ApiResponse>
                    """.encode(),
                )
                result = fetch_namecheap_domains()
                self.assertEqual(result["errors"], {})
                self.assertEqual(result["updates"][domain.pk]["change"], "updated")
                domain.refresh_from_db()
                checkout.refresh_from_db()
                self.assertFalse(domain.expired)
                self.assertTrue(domain.auto_renew)
                self.assertEqual(domain.domain_status_id, status.pk)
                self.assertEqual(checkout.domain_id, domain.pk)
                self.assertEqual(type(domain).objects.count(), 1)
                self.assertFalse(domain.domainnote_set.exists())


class NamecheapResetDNSTests(SimpleTestCase):
    config = SimpleNamespace(api_username="api-user", api_key="test-key", username="user", client_ip="192.0.2.1")

    @staticmethod
    def domain_lookup(name, *, owner="true"):
        return Mock(
            ok=True,
            content=(
                '<ApiResponse xmlns="http://api.namecheap.com/xml.response" Status="OK">'
                '<CommandResponse>'
                f'<DomainGetInfoResult Status="Ok" DomainName="{name}" IsOwner="{owner}"/>'
                '</CommandResponse></ApiResponse>'
            ).encode(),
        )

    @patch("ghostwriter.shepherd.tasks.requests.Session")
    def test_sends_registered_domain_labels(self, mock_session):
        request = mock_session.return_value.get
        reset_response = Mock(
            ok=True,
            content=(
                b'<ApiResponse Status="OK"><CommandResponse>'
                b'<DomainDNSSetHostsResult IsSuccess="true"/>'
                b'</CommandResponse></ApiResponse>'
            ),
        )

        for name, registered, label, suffix in (
            ("example.co.uk", "example.co.uk", "example", "co.uk"),
            ("xn--bcher-kva.example", "xn--bcher-kva.example", "xn--bcher-kva", "example"),
            ("xn--bcher-kva.co.uk", "BÜCHER.CO.UK.", "xn--bcher-kva", "co.uk"),
        ):
            with self.subTest(name=name):
                request.reset_mock()
                request.side_effect = [self.domain_lookup(registered), reset_response]
                result = namecheap_reset_dns(self.config, SimpleNamespace(name=name))

                self.assertEqual(result, {"result": "reset", "error": ""})
                self.assertEqual(request.call_count, 2)
                lookup, reset = (call.kwargs["params"] for call in request.call_args_list)
                self.assertEqual(lookup["Command"], "namecheap.domains.getInfo")
                self.assertEqual(lookup["DomainName"], name)
                self.assertNotIn("HostName", lookup)
                self.assertEqual(reset["Command"], "namecheap.domains.dns.setHosts")
                self.assertEqual(reset["SLD"], label)
                self.assertEqual(reset["TLD"], suffix)

    @patch("ghostwriter.shepherd.tasks.requests.Session")
    def test_does_not_reset_without_an_exact_owned_registration(self, mock_session):
        request = mock_session.return_value.get
        for name, lookup_response in (
            ("www.example.co.uk", self.domain_lookup("example.co.uk")),
            ("mail.xn--bcher-kva.co.uk", self.domain_lookup("bücher.co.uk")),
            ("example.co.uk", self.domain_lookup("www.example.co.uk")),
            ("example.co.uk", self.domain_lookup("example.co.uk", owner="false")),
            ("example.co.uk", Mock(ok=True, content=b'<ApiResponse Status="ERROR"/>')),
            ("example.co.uk", Mock(ok=False)),
        ):
            with self.subTest(name=name):
                request.reset_mock()
                request.return_value = lookup_response

                result = namecheap_reset_dns(self.config, SimpleNamespace(name=name))

                self.assertEqual(result["result"], "no action")
                request.assert_called_once()
                self.assertEqual(request.call_args.kwargs["params"]["Command"], "namecheap.domains.getInfo")
                self.assertEqual(request.call_args.kwargs["params"]["DomainName"], name)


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
