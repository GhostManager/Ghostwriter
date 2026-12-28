# Standard Libraries
import logging
from unittest.mock import AsyncMock

from asgiref.sync import async_to_sync

# Django Imports
from django.test import TransactionTestCase

# Ghostwriter Libraries
from ghostwriter.factories import (
    ProjectAssignmentFactory,
    ReportFactory,
    ReportFindingLinkFactory,
    UserFactory,
)
from ghostwriter.reporting.consumers import (
    ReportConsumer,
    ReportFindingConsumer,
    user_can_access_report,
    user_can_access_report_finding,
)
from ghostwriter.rolodex.models import ProjectAssignment

logging.disable(logging.CRITICAL)

PASSWORD = "SuperNaturalReporting!"


class ReportingConsumerAccessTests(TransactionTestCase):
    """Tests for reporting WebSocket access decisions."""

    def setUp(self):
        self.report = ReportFactory()
        self.finding = ReportFindingLinkFactory(report=self.report)
        self.user = UserFactory(password=PASSWORD)
        self.other_user = UserFactory(password=PASSWORD)
        self.inactive_user = UserFactory(password=PASSWORD, is_active=False)
        ProjectAssignmentFactory(project=self.report.project, operator=self.user)

    def test_assigned_user_can_access_report_socket(self):
        self.assertTrue(user_can_access_report(self.report.id, self.user))

    def test_unassigned_user_cannot_access_report_socket(self):
        self.assertFalse(user_can_access_report(self.report.id, self.other_user))

    def test_inactive_user_cannot_access_report_socket(self):
        self.assertFalse(user_can_access_report(self.report.id, self.inactive_user))

    def test_missing_report_denies_socket_access(self):
        self.assertFalse(user_can_access_report(0, self.user))

    def test_non_integer_report_id_denies_socket_access(self):
        self.assertFalse(user_can_access_report("abc", self.user))

    def test_none_report_id_denies_socket_access(self):
        self.assertFalse(user_can_access_report(None, self.user))

    def test_assigned_user_can_access_report_finding_socket(self):
        self.assertTrue(user_can_access_report_finding(self.finding.id, self.user))

    def test_unassigned_user_cannot_access_report_finding_socket(self):
        self.assertFalse(
            user_can_access_report_finding(self.finding.id, self.other_user)
        )

    def test_inactive_user_cannot_access_report_finding_socket(self):
        self.assertFalse(
            user_can_access_report_finding(self.finding.id, self.inactive_user)
        )

    def test_missing_report_finding_denies_socket_access(self):
        self.assertFalse(user_can_access_report_finding(0, self.user))

    def test_non_integer_finding_id_denies_socket_access(self):
        self.assertFalse(user_can_access_report_finding("abc", self.user))

    def test_none_finding_id_denies_socket_access(self):
        self.assertFalse(user_can_access_report_finding(None, self.user))

    def test_report_notifications_require_current_membership_and_server_origin(self):
        self.client.force_login(self.user)
        report = ReportConsumer()
        report.report_id = self.report.pk
        finding = ReportFindingConsumer()
        finding.finding_id = self.finding.pk
        for consumer in (report, finding):
            consumer.scope = {"user": self.user, "session": self.client.session}
            consumer.channel_layer = AsyncMock()
            consumer.send = AsyncMock()
            consumer.close = AsyncMock()
            async_to_sync(consumer.receive)(text_data='{"message":"forged"}')
            consumer.channel_layer.group_send.assert_not_awaited()
            async_to_sync(consumer.message)({"message": "authorized"})
            consumer.send.assert_awaited_once()
        ProjectAssignment.objects.filter(project=self.report.project, operator=self.user).delete()
        for handler in (report.status_update, finding.message):
            async_to_sync(handler)({"message": "revoked"})
        for consumer in (report, finding):
            consumer.close.assert_awaited_once_with(code=4403)
            consumer.send.assert_awaited_once()
