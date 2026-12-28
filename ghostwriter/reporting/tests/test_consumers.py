# Standard Libraries
import logging
from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from unittest.mock import AsyncMock, patch

# Django Imports
from django.test import TransactionTestCase, override_settings

# 3rd Party Libraries
from channels.layers import InMemoryChannelLayer
from channels.routing import URLRouter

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
from ghostwriter.reporting.routing import websocket_urlpatterns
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

    @override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
    async def test_denied_report_and_finding_handshakes(self):
        self.user.require_mfa = True
        for user in (self.other_user, self.user):
            for path in (f"/ws/reports/{self.report.pk}/", f"/ws/reports/findings/{self.finding.pk}/"):
                with self.subTest(user=user.pk, path=path), patch.object(
                    InMemoryChannelLayer, "group_add", new_callable=AsyncMock
                ) as join:
                    socket = ApplicationCommunicator(URLRouter(websocket_urlpatterns),
                                                     {"type": "websocket", "path": path, "user": user})
                    await socket.send_input({"type": "websocket.connect"})
                    self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
                    self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 4403})
                    await socket.wait()
                    join.assert_not_awaited()

    def test_rotated_session_can_reconnect_but_original_socket_cannot_deliver(self):
        self.client.force_login(self.user)
        consumer = ReportConsumer()
        consumer.report_id = self.report.pk
        consumer.scope = {"user": self.user, "session": self.client.session}
        consumer.close = AsyncMock()
        consumer.send = AsyncMock()
        replacement = self.client.session
        replacement.cycle_key()
        async_to_sync(consumer.message)({"message": "private"})
        consumer.close.assert_awaited_once_with(code=1012)
        consumer.send.assert_not_awaited()
        async_to_sync(consumer.message)({"message": "queued"})
        consumer.close.assert_awaited_once_with(code=1012)
        consumer.send.assert_not_awaited()
        consumer = ReportConsumer()
        consumer.report_id = self.report.pk
        consumer.close = AsyncMock()
        consumer.send = AsyncMock()
        consumer.scope = {"session": replacement, "user": self.user}
        async_to_sync(consumer.message)({"message": "allowed"})
        consumer.send.assert_awaited_once()
        type(self.user).objects.filter(pk=self.user.pk).update(require_mfa=True)
        async_to_sync(consumer.message)({"message": "private"})
        consumer.close.assert_awaited_with(code=4403)
        consumer.send.assert_awaited_once()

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
            async_to_sync(handler)({"message": "queued"})
        for consumer in (report, finding):
            consumer.close.assert_awaited_once_with(code=4403)
            consumer.send.assert_awaited_once()
