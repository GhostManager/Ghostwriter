"""Tests for Shepherd background tasks."""

# Standard Libraries
from datetime import date, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

# Django Imports
from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase

# Ghostwriter Libraries
from ghostwriter.factories import (
    DomainFactory,
    DomainStatusFactory,
    HealthStatusFactory,
    HistoryFactory,
    NamecheapConfigurationFactory,
    ProjectFactory,
    ServerHistoryFactory,
    ServerStatusFactory,
    SlackConfigurationFactory,
    StaticServerFactory,
    VirusTotalConfigurationFactory,
    WhoisStatusFactory,
)
from ghostwriter.modules.review import DomainReview, VirusTotalRequestError
from ghostwriter.shepherd.models import Domain
from ghostwriter.shepherd.tasks import check_domains, check_expiration, fetch_namecheap_domains, namecheap_reset_dns, release_domains, release_servers, scan_servers

LEGACY_DGA_REASON = "Domain is tagged with `DGA` for domain generation algorithm, and likely flagged for malware."



class ServerInventoryTaskTests(TestCase):
    def setUp(self):
        self.available = ServerStatusFactory(server_status="Available")
        self.unavailable = ServerStatusFactory(server_status="Unavailable")
        self.server = StaticServerFactory(server_status=self.unavailable)
        self.checkout = ServerHistoryFactory(
            server=self.server, end_date=date.today() - timedelta(days=1),
            project=ProjectFactory(slack_channel="previous-project"),
        )

    def test_hasura_status_guard_checks_latest_reservation(self):
        table = type(self.server).objects.filter(pk=self.server.pk)
        ServerHistoryFactory(server=self.server, end_date=date.today())
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('hasura.user', %s, true)", ['{"x-hasura-role":"user"}'])
        with self.assertRaises(IntegrityError), transaction.atomic():
            table.update(server_status=self.available)
        self.assertEqual(table.update(name="renamed.example"), 1)
        ServerHistoryFactory(server=self.server, end_date=date.today() - timedelta(days=1))
        self.assertEqual(table.update(server_status=self.available), 1)

    @patch("ghostwriter.shepherd.tasks.nmap.PortScanner")
    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    def test_active_only_selects_checked_out_servers(self, slack, scanner):
        StaticServerFactory(server_status=self.available)
        StaticServerFactory(server_status=ServerStatusFactory(server_status="Reserved"))
        scan_servers(only_active=True)
        calls = scanner.return_value.scan.call_args_list
        self.assertEqual([call.args[0] for call in calls], [self.server.ip_address])

    @patch("ghostwriter.shepherd.tasks.nmap.PortScanner")
    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    def test_monitor_routes_only_to_current_project(self, slack_class, scanner_class):
        ServerHistoryFactory(server=self.server, project=ProjectFactory(slack_channel="current-project"))
        StaticServerFactory(server_status=self.unavailable)
        scanner = scanner_class.return_value
        scanner.all_hosts.return_value = ["192.0.2.1"]
        host = MagicMock()
        host.all_protocols.return_value = ["tcp"]
        host.__getitem__.return_value = {443: {}}
        scanner.__getitem__.return_value = host
        scan_servers()
        slack_class.return_value.send_msg.assert_called_once_with(
            "Your server, 192.0.2.1, has an open port - 443", "current-project"
        )

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    def test_dry_run_suppresses_tomorrow_reminder(self, slack_class):
        self.checkout.end_date = date.today() + timedelta(days=1)
        self.checkout.save(update_fields=["end_date"])
        with self.captureOnCommitCallbacks(execute=True):
            release_servers(no_action=True)
        slack_class.return_value.send_msg.assert_not_called()
        with self.captureOnCommitCallbacks(execute=True):
            release_servers()
        slack_class.return_value.send_msg.assert_called_once()
        self.server.refresh_from_db()
        self.assertEqual(self.server.server_status, self.unavailable)

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    def test_release_notifies_only_after_commit(self, slack_class):
        with self.captureOnCommitCallbacks(execute=True):
            result = release_servers()
            self.assertEqual(result[self.server.pk]["change"], "released")
            slack_class.return_value.send_msg.assert_not_called()
        self.server.refresh_from_db()
        self.assertEqual(self.server.server_status, self.available)
        slack_class.return_value.send_msg.assert_called_once_with(
            f"Your server, {self.server.ip_address}, has been released.", "previous-project"
        )

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    def test_release_rechecks_reservation_under_lock(self, slack_class):
        # Simulate a replacement reservation between candidate selection and locking.
        def replace_before_lock(execute, sql, params, many, context):
            if "FOR UPDATE" in sql and '"shepherd_staticserver"' in sql:
                ServerHistoryFactory(server=self.server, end_date=date.today() + timedelta(days=7))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(replace_before_lock), self.captureOnCommitCallbacks(execute=True):
            result = release_servers()
        self.assertNotIn(self.server.pk, result)
        self.server.refresh_from_db()
        self.assertEqual(self.server.server_status, self.unavailable)
        slack_class.return_value.send_msg.assert_not_called()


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
        self.healthy_status = HealthStatusFactory(health_status="Healthy")
        self.burned_status = HealthStatusFactory(health_status="Burned")
        domain_status = DomainStatusFactory(domain_status="Available")
        self.domain = DomainFactory(
            name="app.example.com",
            domain_status=domain_status,
            health_status=self.healthy_status,
            categorization={"Existing source": "Existing category"},
            burned_explanation="",
        )
        VirusTotalConfigurationFactory(enable=True, sleep_time=0)
        SlackConfigurationFactory(enable=False)

    def record_virustotal_burn(self, reason=LEGACY_DGA_REASON):
        self.domain.health_status = self.burned_status
        self.domain.burned_explanation = reason
        self.domain.virustotal_burned = True
        self.domain.virustotal_recovery = True
        self.domain.save(update_fields=["health_status", "burned_explanation", "virustotal_burned", "virustotal_recovery"])

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_batch_rechecks_active_domains_and_restores_virustotal_burns(self, mock_get, mock_slack):
        self.record_virustotal_burn()
        scanner_reason = "1 VirusTotal scanner(s) flagged the domain as malicious.\nTest scanner (phishing)"
        scanner_burn = DomainFactory(
            domain_status=self.domain.domain_status,
            health_status=self.burned_status,
            burned_explanation=scanner_reason,
            virustotal_burned=True,
            virustotal_recovery=True,
        )
        manual_burn = DomainFactory(
            domain_status=self.domain.domain_status,
            health_status=self.burned_status,
            burned_explanation="Operator confirmed detection.",
        )
        DomainFactory(
            domain_status=self.domain.domain_status,
            expired=True,
            health_status=self.burned_status,
            burned_explanation=LEGACY_DGA_REASON,
            virustotal_burned=True,
        )
        report = {
            "tags": ["dga"],
            "categories": {"Forcepoint ThreatSeeker": "Newly Registered Websites"},
            "last_analysis_stats": {"malicious": 0, "harmless": 12},
        }
        mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))
        original_status = self.domain.domain_status_id

        results = check_domains()

        self.assertEqual(set(results), {"errors", self.domain.pk, scanner_burn.pk, manual_burn.pk})
        for domain in (self.domain, scanner_burn):
            domain.refresh_from_db()
            self.assertEqual(results[domain.pk]["change"], "restored to healthy")
            self.assertEqual(domain.health_status, self.healthy_status)
            self.assertEqual(domain.virustotal_tags, ["dga"])
            self.assertEqual(domain.burned_explanation, "")
            self.assertFalse(domain.virustotal_burned)
        manual_burn.refresh_from_db()
        self.assertEqual(manual_burn.health_status, self.burned_status)
        self.assertEqual(manual_burn.virustotal_tags, ["dga"])
        self.assertEqual(self.domain.domain_status_id, original_status)
        self.assertEqual(mock_get.call_count, 3)
        mock_slack.return_value.send_msg.assert_not_called()

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_recheck_updates_a_virustotal_burn_reason_without_duplicate_alert(self, mock_get, mock_slack):
        self.record_virustotal_burn()
        report = {"categories": {"Test vendor": "Phishing"}}
        mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))

        results = check_domains(self.domain.pk)

        self.domain.refresh_from_db()
        self.assertEqual(results[self.domain.pk]["change"], "burn reason updated")
        self.assertEqual(self.domain.health_status, self.burned_status)
        self.assertEqual(
            self.domain.burned_explanation, "Test vendor has assigned the domain an undesirable category: Phishing."
        )
        self.assertTrue(self.domain.virustotal_burned)
        mock_slack.return_value.send_msg.assert_not_called()

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_positive_then_clean_scan_preserves_an_operator_burn(self, mock_get, mock_slack):
        self.record_virustotal_burn()
        reason = "Operator confirmed detection."
        domain = Domain.objects.filter(pk=self.domain.pk)
        domain.update(health_status=self.healthy_status)
        domain.update(health_status=self.burned_status, burned_explanation=reason)
        mock_get.side_effect = [
            Mock(ok=True, json=Mock(return_value={"data": {"attributes": {"categories": {"Vendor": "Phishing"}}}})),
            Mock(ok=True, json=Mock(return_value={"data": {"attributes": {"last_analysis_stats": {"malicious": 0}}}})),
        ]
        for _ in range(2):
            check_domains(self.domain.pk)
            self.domain.refresh_from_db()
            self.assertEqual(self.domain.health_status, self.burned_status)
            self.assertEqual(self.domain.burned_explanation, reason)
            self.assertFalse(self.domain.virustotal_burned)
        mock_slack.return_value.send_msg.assert_not_called()

    def test_direct_health_edit_resets_recovery(self):
        self.record_virustotal_burn()
        questionable = HealthStatusFactory(health_status="Questionable")
        Domain.objects.filter(pk=self.domain.pk).update(health_status=questionable)
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.virustotal_burned)
        self.assertFalse(self.domain.virustotal_recovery)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    @patch("ghostwriter.shepherd.tasks.requests.Session")
    def test_virustotal_recovers_while_namecheap_lock_blocks_checkout(self, session, vt_get):
        NamecheapConfigurationFactory()
        self.domain.registrar = "Namecheap"
        self.domain.save(update_fields=["registrar"])
        self.domain.whois_status.whois_status = "Enabled"
        self.domain.whois_status.save(update_fields=["whois_status"])
        session.return_value.get.return_value = Mock(
            ok=True,
            content=b"""<ApiResponse Status="OK"><CommandResponse>
                <DomainGetListResult><Domain Name="app.example.com" IsExpired="false"
                    IsLocked="True" AutoRenew="true" WhoisGuard="ENABLED"
                    Created="01/01/2025" Expires="01/01/2099"/></DomainGetListResult>
                <Paging><TotalItems>1</TotalItems><PageSize>10</PageSize></Paging>
                </CommandResponse></ApiResponse>""",
        )
        self.assertEqual(fetch_namecheap_domains()["errors"], {})
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.registrar_locked)
        self.assertFalse(self.domain.can_checkout)
        self.assertEqual(self.domain.health_status, self.healthy_status)
        self.assertFalse(self.domain.virustotal_recovery)

        Domain.objects.filter(pk=self.domain.pk).update(registrar_locked=False)
        self.assertEqual(fetch_namecheap_domains()["errors"], {})
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.registrar_locked)
        self.assertFalse(self.domain.can_checkout)

        self.record_virustotal_burn()
        self.assertEqual(fetch_namecheap_domains()["errors"], {})
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.virustotal_burned)
        self.assertTrue(self.domain.virustotal_recovery)
        self.assertEqual(self.domain.burned_explanation, LEGACY_DGA_REASON)
        vt_get.return_value = Mock(
            ok=True, json=Mock(return_value={"data": {"attributes": {"last_analysis_stats": {"harmless": 12}}}})
        )
        self.assertEqual(check_domains(self.domain.pk)[self.domain.pk]["change"], "restored to healthy")
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.health_status, self.healthy_status)
        self.assertTrue(self.domain.registrar_locked)
        self.assertFalse(self.domain.can_checkout)

        response = session.return_value.get.return_value
        locked_response = response.content
        response.content = locked_response.replace(b' IsLocked="True"', b'')
        self.assertEqual(fetch_namecheap_domains()["errors"], {})
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.registrar_locked)

        response.content = locked_response.replace(b'IsLocked="True"', b'IsLocked="False"')
        self.assertEqual(fetch_namecheap_domains()["errors"], {})
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.registrar_locked)
        self.assertTrue(self.domain.can_checkout)
        self.assertEqual(self.domain.health_status, self.healthy_status)

        response.content = locked_response
        self.assertEqual(fetch_namecheap_domains()["errors"], {})
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.registrar_locked)
        self.assertFalse(self.domain.can_checkout)
        self.assertEqual(self.domain.health_status, self.healthy_status)

    def test_editing_a_burn_explanation_keeps_virustotal_attribution(self):
        self.record_virustotal_burn()
        Domain.objects.filter(pk=self.domain.pk).update(burned_explanation="Reviewed by an operator.")

        self.domain.refresh_from_db()
        self.assertTrue(self.domain.burned_by_virustotal)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_recovery_preference_can_allow_manual_recovery_or_block_an_automatic_burn(self, mock_get):
        report = {"last_analysis_stats": {"malicious": 0, "harmless": 2}}
        mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))
        self.record_virustotal_burn()
        Domain.objects.filter(pk=self.domain.pk).update(virustotal_recovery=False)

        check_domains(self.domain.pk)

        self.domain.refresh_from_db()
        self.assertTrue(self.domain.burned_by_virustotal)

        questionable = HealthStatusFactory(health_status="Questionable")
        reason = "Operator confirmed a report worth reviewing."
        for health_status in (self.burned_status, questionable):
            with self.subTest(health_status=health_status):
                Domain.objects.filter(pk=self.domain.pk).update(
                    health_status=health_status,
                    burned_explanation=reason,
                    virustotal_burned=False,
                )
                Domain.objects.filter(pk=self.domain.pk).update(virustotal_recovery=True)

                result = check_domains(self.domain.pk)[self.domain.pk]

                self.domain.refresh_from_db()
                self.assertEqual(result["change"], "restored to healthy")
                self.assertEqual(self.domain.health_status, self.healthy_status)
                self.assertEqual(self.domain.burned_explanation, reason)
                self.assertFalse(self.domain.virustotal_burned)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_unavailable_or_incomplete_report_leaves_legacy_burn_in_place(self, mock_get):
        self.record_virustotal_burn()
        mock_get.side_effect = [
            Mock(ok=False, status_code=404),
            Mock(ok=True, json=Mock(return_value={"data": {"attributes": {"tags": ["dga"]}}})),
        ]

        for expected_change in ("error", "recheck inconclusive"):
            Domain.objects.filter(pk=self.domain.pk).update(virustotal_retry_after=date.today())
            results = check_domains(self.domain.pk)

            self.domain.refresh_from_db()
            self.assertEqual(results[self.domain.pk]["change"], expected_change)
            self.assertEqual(self.domain.health_status, self.burned_status)
            self.assertEqual(self.domain.burned_explanation, LEGACY_DGA_REASON)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_inconclusive_reports_leave_burn_until_a_scanner_returns_a_clean_verdict(self, mock_get):
        self.record_virustotal_burn()
        reports = (
            {"last_analysis_stats": {"malicious": 0, "timeout": 2}},
            {"last_analysis_results": {"Scanner": {"category": "timeout"}}},
        )
        for report in reports:
            with self.subTest(report=report):
                mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))

                result = check_domains(self.domain.pk)[self.domain.pk]

                self.domain.refresh_from_db()
                self.assertEqual(result["change"], "recheck inconclusive")
                self.assertTrue(self.domain.burned_by_virustotal)

        report = {
            "last_analysis_stats": {"malicious": 0, "timeout": 2},
            "last_analysis_results": {"Scanner": {"category": "harmless"}},
        }
        mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))

        result = check_domains(self.domain.pk)[self.domain.pk]

        self.domain.refresh_from_db()
        self.assertEqual(result["change"], "restored to healthy")
        self.assertEqual(self.domain.health_status, self.healthy_status)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_suspicious_verdict_burns_and_prevents_recovery_even_with_clean_verdict(self, mock_get):
        reports = (
            {"last_analysis_stats": {"suspicious": 5}},
            {
                "last_analysis_results": {"Scanner": {"category": "suspicious"}},
                "last_analysis_stats": {"undetected": 1},
            },
        )
        for report, expected in zip(reports, ("burned", "burn reason updated")):
            mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))
            self.assertEqual(check_domains(self.domain.pk)[self.domain.pk]["change"], expected)
            self.domain.refresh_from_db()
            self.assertTrue(self.domain.burned_by_virustotal)
            self.assertIn("flagged the domain as suspicious", self.domain.burned_explanation)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_individual_refresh_skips_expired_registration_with_future_expiration(self, mock_get):
        self.domain.expired = True
        self.domain.save(update_fields=["expired"])
        self.assertFalse(self.domain.expired_by_date())

        self.assertEqual(check_domains(self.domain.pk), {"errors": {}})
        mock_get.assert_not_called()

    def test_expiration_check_preserves_inventory_and_health(self):
        self.record_virustotal_burn()
        reserved = DomainStatusFactory(domain_status="Reserved")
        self.domain.domain_status = reserved
        self.domain.auto_renew = False
        self.domain.expiration = date.today() - timedelta(days=1)
        self.domain.save(update_fields=["domain_status", "auto_renew", "expiration"])
        renewing = DomainFactory(
            domain_status=reserved, auto_renew=True, expiration=date.today() - timedelta(days=1)
        )

        results = check_expiration()["updates"]

        self.domain.refresh_from_db()
        renewing.refresh_from_db()
        self.assertEqual(results[self.domain.pk]["change"], "expired")
        self.assertTrue(self.domain.expired)
        self.assertEqual(self.domain.domain_status, reserved)
        self.assertTrue(self.domain.burned_by_virustotal)
        self.assertEqual(results[renewing.pk]["change"], "auto-renewed")
        self.assertEqual(renewing.domain_status, reserved)
        self.assertFalse(renewing.is_expired())

    def test_graphql_inventory_update_requires_checkout_release(self):
        available = self.domain.domain_status
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        domain = Domain.objects.filter(pk=self.domain.pk)
        domain.update(domain_status=unavailable)
        HistoryFactory(domain=self.domain, end_date=date.today() + timedelta(days=1))

        with self.assertRaisesMessage(IntegrityError, "Release the current checkout"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('hasura.user', %s, true)", ['{"x-hasura-role":"user"}'])
            domain.update(domain_status=available)

        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, unavailable)
        self.assertEqual(domain.update(domain_status=available), 1)

    def test_expiration_task_does_not_overwrite_a_concurrent_date_change(self):
        overdue = date.today() - timedelta(days=1)
        renewed = date.today() + timedelta(days=90)
        filter_domains = Domain.objects.filter

        def renew_before_update(**kwargs):
            if kwargs.get("pk") == self.domain.pk:
                filter_domains(pk=self.domain.pk).update(expiration=renewed)
            return filter_domains(**kwargs)

        for auto_renew in (False, True):
            with self.subTest(auto_renew=auto_renew):
                filter_domains(pk=self.domain.pk).update(expiration=overdue, auto_renew=auto_renew)
                with patch.object(Domain.objects, "filter", side_effect=renew_before_update):
                    result = check_expiration()["updates"][self.domain.pk]
                self.domain.refresh_from_db()
                self.assertEqual(result["change"], "domain changed during expiration check")
                self.assertEqual(self.domain.expiration, renewed)
                self.assertFalse(self.domain.expired)

    def test_status_migration_preserves_health_and_current_checkouts(self):
        migration = import_module("ghostwriter.shepherd.migrations.0056_separate_domain_inventory_from_health")
        legacy_burned = DomainStatusFactory(domain_status="Burned")
        legacy_expired = DomainStatusFactory(domain_status="Expired")
        checked_out = DomainFactory(domain_status=legacy_burned, health_status=self.burned_status)
        HistoryFactory(domain=checked_out)
        historical = DomainFactory(
            domain_status=legacy_expired, expired=False, expiration=date.today() + timedelta(days=30)
        )
        needs_review = DomainFactory(domain_status=legacy_burned, health_status=self.burned_status)

        migration.migrate_inventory_statuses(apps, connection.schema_editor())

        checked_out.refresh_from_db()
        historical.refresh_from_db()
        needs_review.refresh_from_db()
        self.assertEqual(checked_out.domain_status.domain_status, "Unavailable")
        self.assertEqual(checked_out.health_status, self.burned_status)
        self.assertEqual(historical.domain_status.domain_status, "Reserved")
        self.assertTrue(historical.expired)
        self.assertTrue(historical.is_expired())
        self.assertEqual(needs_review.domain_status.domain_status, "Reserved")
        self.assertEqual(needs_review.health_status, self.burned_status)
        self.assertFalse(type(legacy_burned).objects.filter(domain_status__in=["Burned", "Expired"]).exists())

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_individual_recheck_preserves_a_manual_burn_added_during_lookup(self, mock_get):
        self.record_virustotal_burn()
        reason = "Operator confirmed detection during the review."

        def update_burn_reason(*args, **kwargs):
            Domain.objects.filter(pk=self.domain.pk).update(burned_explanation=reason)
            report = {"last_analysis_stats": {"malicious": 0, "harmless": 12}}
            return Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))

        mock_get.side_effect = update_burn_reason
        results = check_domains(self.domain.pk)

        self.domain.refresh_from_db()
        self.assertEqual(results[self.domain.pk]["change"], "domain changed during recheck")
        self.assertEqual(self.domain.health_status, self.burned_status)
        self.assertEqual(self.domain.burned_explanation, reason)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_older_clean_recheck_cannot_overwrite_newer_unchanged_burn(self, mock_get):
        reason = "Vendor has assigned the domain an undesirable category: Phishing."
        self.record_virustotal_burn(reason)
        categories = {"Vendor": "Phishing"}
        Domain.objects.filter(pk=self.domain.pk).update(categorization=categories, last_health_check=date.today())
        newer = Mock(ok=True, json=Mock(return_value={"data": {"attributes": {"categories": categories}}}))
        older = Mock(
            ok=True, json=Mock(return_value={"data": {"attributes": {"last_analysis_stats": {"harmless": 8}}}})
        )

        def complete_newer_recheck(*args, **kwargs):
            mock_get.side_effect = None
            mock_get.return_value = newer
            self.assertEqual(check_domains(self.domain.pk)[self.domain.pk]["change"], "no action")
            return older

        mock_get.side_effect = complete_newer_recheck
        result = check_domains(self.domain.pk)[self.domain.pk]

        self.domain.refresh_from_db()
        self.assertEqual(result["change"], "domain changed during recheck")
        self.assertTrue(self.domain.burned_by_virustotal)
        self.assertEqual(self.domain.burned_explanation, reason)
        self.assertEqual(self.domain.categorization, categories)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_conflicting_burn_finding_preserves_completed_review(self, mock_get):
        self.record_virustotal_burn()
        clean = Mock(
            ok=True, json=Mock(return_value={"data": {"attributes": {"last_analysis_stats": {"harmless": 8}}}})
        )
        findings = Mock(
            ok=True, json=Mock(return_value={"data": {"attributes": {"categories": {"Vendor": "Phishing"}}}})
        )

        def complete_clean_recheck(*args, **kwargs):
            mock_get.side_effect = [clean]
            self.assertEqual(check_domains(self.domain.pk)[self.domain.pk]["change"], "restored to healthy")
            return findings

        mock_get.side_effect = complete_clean_recheck
        self.assertEqual(check_domains(self.domain.pk)[self.domain.pk]["change"], "domain changed during recheck")
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.health_status, self.healthy_status)
        self.assertEqual(mock_get.call_count, 2)

    def test_renamed_domain_becomes_due_for_review(self):
        domain = Domain.objects.filter(pk=self.domain.pk)
        retry = date.today() + timedelta(days=7)
        domain.update(virustotal_retry_after=retry)
        domain.update(name=self.domain.name)
        self.assertFalse(domain.due_for_virustotal().exists())
        domain.update(name="corrected.example.com")
        self.domain.refresh_from_db()
        self.assertIsNone(self.domain.virustotal_retry_after)
        self.assertTrue(domain.due_for_virustotal().exists())

    def test_migration_recognizes_older_automatic_burns_and_preserves_manual_or_mixed_reasons(self):
        migration = import_module("ghostwriter.shepherd.migrations.0055_virustotal_burn_tracking")
        scanner_reason = (
            "2 VirusTotal scanner(s) flagged the domain as malicious:\nScanner (phishing)\nVendor (malware)"
        )
        category_reason = "Vendor has assigned the domain an undesirable category: Phishing."
        cases = (
            (LEGACY_DGA_REASON, True),
            (scanner_reason, True),
            (category_reason, True),
            (LEGACY_DGA_REASON + "\n" + category_reason, True),
            (scanner_reason + "\nOperator confirmed detection.", False),
            ("Operator confirmed detection.", False),
        )
        rows = [
            (
                DomainFactory(
                    domain_status=self.domain.domain_status,
                    health_status=self.burned_status,
                    burned_explanation=reason,
                    last_health_check=self.domain.creation,
                ),
                automatic,
            )
            for reason, automatic in cases
        ]
        explicitly_burned = DomainFactory(
            domain_status=DomainStatusFactory(domain_status="Burned"),
            health_status=self.burned_status,
            burned_explanation=LEGACY_DGA_REASON,
            last_health_check=self.domain.creation,
        )
        rows.append((explicitly_burned, False))

        migration.backfill_virustotal_burns(apps, connection.schema_editor())

        for domain, automatic in rows:
            with self.subTest(domain=domain.name):
                domain.refresh_from_db()
                self.assertEqual(domain.virustotal_burned, automatic)

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_informational_tags_and_votes_do_not_burn_or_notify(self, mock_get, mock_slack):
        tags = ["dga", "newly-registered", "potential-c2"]
        categories = {"Vendor": "Newly Registered Domains"}
        mock_get.return_value = Mock(
            ok=True,
            json=Mock(
                return_value={
                    "data": {
                        "attributes": {
                            "tags": tags,
                            "categories": categories,
                            "last_analysis_stats": {"malicious": 0, "undetected": 1},
                            "total_votes": {"malicious": 1, "harmless": 0},
                            "reputation": -1,
                        }
                    }
                }
            ),
        )

        results = check_domains(self.domain.pk)

        self.domain.refresh_from_db()
        self.assertEqual(results["errors"], {})
        self.assertEqual(self.domain.health_status.health_status, "Healthy")
        self.assertEqual(self.domain.burned_explanation, "")
        self.assertEqual(self.domain.categorization, categories)
        self.assertEqual(self.domain.virustotal_tags, tags)
        mock_slack.return_value.send_msg.assert_not_called()

        mock_get.return_value.json.return_value = {"data": {"attributes": {"categories": categories}}}
        check_domains(self.domain.pk)

        self.domain.refresh_from_db()
        self.assertEqual(self.domain.virustotal_tags, [])
        mock_slack.return_value.send_msg.assert_not_called()

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_bad_category_burns_and_notifies_even_with_informational_tags(self, mock_get, mock_slack):
        for category in ("Phishing", "Known infection source", "Parked domain. BOT NETWORKS."):
            with self.subTest(category=category):
                mock_slack.reset_mock()
                Domain.objects.filter(pk=self.domain.pk).update(health_status=self.healthy_status)
                attributes = {"tags": ["dga"], "categories": {"Test vendor": category}}
                mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": attributes}}))

                results = check_domains(self.domain.pk)

                self.domain.refresh_from_db()
                self.assertEqual(results[self.domain.pk]["change"], "burned")
                self.assertEqual(self.domain.health_status.health_status, "Burned")
                self.assertIn(
                    "Test vendor has assigned the domain an undesirable category", self.domain.burned_explanation
                )
                self.assertNotIn("DGA", self.domain.burned_explanation)
                self.assertTrue(self.domain.virustotal_burned)
                self.assertTrue(self.domain.virustotal_recovery)
                self.assertEqual(self.domain.categorization, attributes["categories"])
                self.assertEqual(self.domain.virustotal_tags, ["dga"])
                mock_slack.return_value.send_msg.assert_called_once()
                self.assertEqual(
                    mock_slack.return_value.send_msg.call_args.kwargs["message"], f"Domain burned: {self.domain.name}"
                )

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_burn_alert_uses_default_channel_and_any_current_checkout_project(self, mock_get, mock_slack):
        Domain.objects.filter(pk=self.domain.pk).update(domain_status=DomainStatusFactory(domain_status="Unavailable"))
        checkout = HistoryFactory(domain=self.domain, project=ProjectFactory(slack_channel=""))
        project = ProjectFactory(slack_channel="#assessment")
        report = {"categories": {"Vendor": "Phishing"}}
        mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": report}}))

        for checkout_project, channels in ((checkout.project, [None]), (project, [None, "#assessment"])):
            with self.subTest(project=checkout_project):
                checkout.project = checkout_project
                checkout.client = checkout_project.client
                checkout.save(update_fields=["project", "client"])
                mock_slack.reset_mock()
                Domain.objects.filter(pk=self.domain.pk).update(health_status=self.healthy_status)

                results = check_domains(self.domain.pk)

                self.assertEqual(results["errors"], {})
                self.assertEqual(results[self.domain.pk]["change"], "burned")
                messages = mock_slack.return_value.send_msg.call_args_list
                self.assertEqual([message.kwargs["channel"] for message in messages], channels)

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_malicious_scanner_verdict_burns_and_notifies_without_vendor_categories(self, mock_get, mock_slack):
        for attributes in (
            {"last_analysis_stats": {"malicious": 1}},
            {"last_analysis_results": {"Test scanner": {"category": "malicious", "result": "phishing"}}},
        ):
            with self.subTest(attributes=attributes):
                mock_slack.reset_mock()
                Domain.objects.filter(pk=self.domain.pk).update(health_status=self.healthy_status)
                mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": attributes}}))

                results = check_domains(self.domain.pk)

                self.domain.refresh_from_db()
                self.assertEqual(results[self.domain.pk]["change"], "burned")
                self.assertEqual(self.domain.health_status.health_status, "Burned")
                self.assertIn(
                    "1 VirusTotal scanner(s) flagged the domain as malicious.", self.domain.burned_explanation
                )
                mock_slack.return_value.send_msg.assert_called_once()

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

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_completed_burn_survives_later_quota_error(self, mock_get):
        other = DomainFactory(name="z.example.com", health_status=self.healthy_status)
        mock_get.side_effect = [
            Mock(ok=True, json=Mock(return_value={"data": {"attributes": {"last_analysis_stats": {"malicious": 1}}}})),
            Mock(ok=False, status_code=429),
        ]

        with self.assertRaisesRegex(VirusTotalRequestError, "HTTP 429"):
            check_domains()

        self.domain.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(self.domain.burned_by_virustotal)
        self.assertEqual(self.domain.virustotal_review_revision, 1)
        self.assertEqual(other.virustotal_review_revision, 0)

        mock_get.side_effect = [
            Mock(ok=True, json=Mock(return_value={"data": {"attributes": {"last_analysis_stats": {"undetected": 1}}}})),
            Mock(ok=False, status_code=429),
        ]
        with self.assertRaisesRegex(VirusTotalRequestError, "HTTP 429"):
            check_domains()
        other.refresh_from_db()
        self.assertEqual(other.virustotal_review_revision, 1)

    @patch("ghostwriter.shepherd.tasks.namecheap_reset_dns")
    def test_release_skips_invalid_dates_and_continues(self, reset_dns):
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        NamecheapConfigurationFactory(enable=True)
        Domain.objects.filter(pk=self.domain.pk).update(
            domain_status=unavailable, expiration=self.domain.creation - timedelta(days=1),
            reset_dns=True, registrar="Namecheap",
        )
        valid = DomainFactory(domain_status=unavailable)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run), patch("ghostwriter.shepherd.tasks.logger.warning") as warning:
                result = release_domains(no_action=dry_run)
                reason = result["errors"][self.domain.name]
                self.assertIn("expiration date", reason)
                warning.assert_called_once_with(
                    "Skipping domain %s (id=%s) during release: %s", self.domain.name, self.domain.pk, reason
                )
                self.assertEqual(result[valid.pk]["change"], "no action" if dry_run else "released")
                self.domain.refresh_from_db()
                valid.refresh_from_db()
                self.assertEqual(self.domain.domain_status, unavailable)
                self.assertEqual(valid.domain_status.domain_status, "Unavailable" if dry_run else "Available")
        reset_dns.assert_not_called()

    @patch("ghostwriter.shepherd.tasks.SlackNotification")
    def test_reminder_uses_checkout_end_date_when_project_ends_later(self, slack):
        tomorrow = date.today() + timedelta(days=1)
        Domain.objects.filter(pk=self.domain.pk).update(domain_status=DomainStatusFactory(domain_status="Unavailable"))
        checkout = HistoryFactory(domain=self.domain, end_date=tomorrow, project__end_date=tomorrow + timedelta(days=7))
        slack.return_value.enabled = True
        slack.return_value.send_msg.return_value = None

        release_domains()

        slack.return_value.send_msg.assert_called_once_with(
            f"Your checkout for {self.domain.name} ends on {tomorrow}. Extend the checkout if you still need the domain.",
            checkout.project.slack_channel,
        )

    def test_release_reads_extended_end_date_under_checkout_lock(self):
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        Domain.objects.filter(pk=self.domain.pk).update(domain_status=unavailable)
        checkout = HistoryFactory(domain=self.domain, end_date=date.today() - timedelta(days=1))

        def extend_before_lock(execute, sql, params, many, context):
            if 'FROM "shepherd_history"' in sql and "FOR UPDATE" in sql:
                type(checkout).objects.filter(pk=checkout.pk).update(end_date=date.today() + timedelta(days=7))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(extend_before_lock):
            result = release_domains()
        self.assertNotIn(self.domain.pk, result)
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, unavailable)

    def test_old_checkout_date_does_not_extend_newer_booking(self):
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        self.domain.domain_status = unavailable
        self.domain.save(update_fields=["domain_status"])
        HistoryFactory(domain=self.domain, end_date=date.today() + timedelta(days=5))
        HistoryFactory(domain=self.domain, end_date=date.today() - timedelta(days=1))

        self.assertFalse(self.domain.current_checkout())
        self.assertEqual(release_domains(no_action=True)[self.domain.pk]["change"], "no action")
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, unavailable)
        self.assertEqual(release_domains()[self.domain.pk]["change"], "released")

        available = Domain.objects.get(pk=self.domain.pk).domain_status
        self.assertEqual(available.domain_status, "Available")
        Domain.objects.filter(pk=self.domain.pk).update(domain_status=unavailable)
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('hasura.user', %s, true)", ['{"x-hasura-role":"user"}'])
        self.assertEqual(Domain.objects.filter(pk=self.domain.pk).update(domain_status=available), 1)

    @patch("ghostwriter.modules.review.sleep")
    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_missing_report_preserves_domain_and_continues_batch(self, mock_get, mock_sleep):
        self.domain.last_health_check = self.domain.creation
        self.domain.burned_explanation = "Previous health check explanation"
        self.domain.virustotal_tags = ["dga"]
        self.domain.save(update_fields=["last_health_check", "burned_explanation", "virustotal_tags"])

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
                Domain.objects.filter(pk=self.domain.pk).update(virustotal_retry_after=None)
                mock_get.reset_mock()
                mock_sleep.reset_mock()
                missing_report = Mock(ok=False, status_code=404, json=parse_json)
                mock_get.side_effect = lambda url, **kwargs: (
                    missing_report if url.endswith("/" + self.domain.name) else available_report
                )

                results = check_domains()

                self.domain.refresh_from_db()
                other_domain.refresh_from_db()
                self.assertEqual(self.domain.categorization, original_categories)
                self.assertEqual(self.domain.last_health_check, original_health_check)
                self.assertEqual(self.domain.health_status_id, original_health_status)
                self.assertEqual(self.domain.burned_explanation, original_explanation)
                self.assertEqual(self.domain.virustotal_tags, ["dga"])
                self.assertEqual(results[self.domain.pk]["change"], "error")
                self.assertIn("HTTP 404", results["errors"][self.domain.name])
                self.assertEqual(results[other_domain.pk]["vt_results"]["categories"], categories)
                self.assertEqual(other_domain.categorization, categories)
                self.assertIsNotNone(other_domain.last_health_check)
                self.assertNotIn(other_domain.name, results["errors"])
                self.assertEqual(mock_get.call_count, 2)
                self.assertEqual(mock_sleep.call_count, 2)

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_stale_missing_report_does_not_set_cooldown(self, mock_get):
        def missing_report(*args, **kwargs):
            Domain.objects.filter(pk=self.domain.pk).update(virustotal_review_revision=1)
            return Mock(ok=False, status_code=404)

        mock_get.side_effect = missing_report
        results = check_domains(self.domain.pk)

        self.domain.refresh_from_db()
        self.assertIsNone(self.domain.virustotal_retry_after)
        self.assertEqual(results[self.domain.pk]["change"], "domain changed during recheck")

    @patch("ghostwriter.modules.review.DomainReview.session.get")
    def test_missing_report_skips_requests_until_retry_date(self, mock_get):
        mock_get.return_value = Mock(ok=False, status_code=404)
        check_domains(self.domain.pk)
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.virustotal_retry_after, date.today() + timedelta(days=7))

        other = DomainFactory(health_status=self.healthy_status)
        mock_get.reset_mock()
        mock_get.return_value = Mock(ok=True, json=Mock(return_value={"data": {"attributes": {}}}))
        check_domains(self.domain.pk)
        results = check_domains()
        self.assertNotIn(self.domain.pk, results)
        self.assertIn(other.pk, results)
        mock_get.assert_called_once()
        self.assertTrue(mock_get.call_args.args[0].endswith("/" + other.name))

        Domain.objects.filter(pk=self.domain.pk).update(virustotal_retry_after=date.today())
        check_domains(self.domain.pk)
        self.domain.refresh_from_db()
        self.assertIsNone(self.domain.virustotal_retry_after)
        self.assertEqual(mock_get.call_count, 2)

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


class VirusTotalRecoveryMigrationTests(TransactionTestCase):
    def test_migration_initializes_recovery_from_burn_attribution(self):
        previous = [("shepherd", "0056_separate_domain_inventory_from_health")]
        current = [("shepherd", "0057_virustotal_recovery_flag")]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes("shepherd")
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(previous)
        old_apps = executor.loader.project_state(previous).apps
        old_domain = old_apps.get_model("shepherd", "Domain")
        burned, _ = old_apps.get_model("shepherd", "HealthStatus").objects.get_or_create(health_status="Burned")
        available, _ = old_apps.get_model("shepherd", "DomainStatus").objects.get_or_create(domain_status="Available")
        whois, _ = old_apps.get_model("shepherd", "WhoisStatus").objects.get_or_create(whois_status="Enabled")
        expected = {}
        for attributed in (False, True):
            domain = old_domain.objects.create(
                name=f"burn-{int(attributed)}.example",
                domain_status=available,
                whois_status=whois,
                health_status=burned,
                creation=date.today(),
                expiration=date.today() + timedelta(days=1),
                virustotal_burned=attributed,
            )
            expected[domain.pk] = (attributed, attributed)

        MigrationExecutor(connection).migrate(current)

        actual = Domain.objects.filter(pk__in=expected).values_list("pk", "virustotal_recovery", "virustotal_burned")
        self.assertEqual({pk: (allowed, attributed) for pk, allowed, attributed in actual}, expected)
