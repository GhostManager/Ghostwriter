"""This contains all the WebSocket consumers used by the Reporting application."""

# Standard Libraries
import json

# 3rd Party Libraries
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from ghostwriter.modules.websocket import current_socket_user, deny_socket_connection, socket_user_allowed

# Ghostwriter Libraries
from ghostwriter.reporting.models import Report, ReportFindingLink


def user_can_access_report(report_id, user):
    """Return whether the user can connect to a report WebSocket group."""
    if not socket_user_allowed(user):
        return False
    try:
        report = Report.objects.get(pk=report_id)
    except (Report.DoesNotExist, ValueError, TypeError):
        return False
    return report.user_can_view(user)


def user_can_access_report_finding(finding_id, user):
    """Return whether the user can connect to a report-finding WebSocket group."""
    if not socket_user_allowed(user):
        return False
    try:
        finding = ReportFindingLink.objects.get(pk=finding_id)
    except (ReportFindingLink.DoesNotExist, ValueError, TypeError):
        return False
    return finding.user_can_view(user)


user_can_access_report_async = database_sync_to_async(user_can_access_report)
user_can_access_report_finding_async = database_sync_to_async(user_can_access_report_finding)


class ReportConsumer(AsyncWebsocketConsumer):
    """Handle notifications related to individual :model:`reporting.Report` entries over WebSockets."""

    def __init__(self):
        super().__init__()
        self.user = None
        self.report_id = None
        self.report_group_name = None

    async def connect(self):
        self.user = self.scope["user"]
        self.report_id = self.scope["url_route"]["kwargs"]["report_id"]
        if not await user_can_access_report_async(self.report_id, self.user):
            await deny_socket_connection(self)

        self.report_group_name = "report_%s" % self.report_id
        await self.channel_layer.group_add(self.report_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if self.report_group_name:
            await self.channel_layer.group_discard(self.report_group_name, self.channel_name)

    # Message type of ``message`` for general communication
    async def message(self, event):
        user = await current_socket_user(self.scope)
        if user is None:
            # A rotated session may already have a valid replacement browser cookie.
            await self.close(code=1012)
            return
        if not await user_can_access_report_async(self.report_id, user):
            await self.close(code=4403)
            return
        message = event["message"]
        await self.send(text_data=json.dumps({"message": message}))

    # Message type of ``status_update`` for report generation status
    async def status_update(self, event):
        await self.message(event)


class ReportFindingConsumer(AsyncWebsocketConsumer):
    """Handle notifications related to individual :model:`reporting.ReportFindingLink` entries over WebSockets."""

    def __init__(self):
        super().__init__()
        self.user = None
        self.finding_id = None
        self.finding_group_name = None

    async def connect(self):
        self.user = self.scope["user"]
        self.finding_id = self.scope["url_route"]["kwargs"]["finding_id"]
        if not await user_can_access_report_finding_async(self.finding_id, self.user):
            await deny_socket_connection(self)

        self.finding_group_name = "finding_%s" % self.finding_id
        await self.channel_layer.group_add(self.finding_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if self.finding_group_name:
            await self.channel_layer.group_discard(self.finding_group_name, self.channel_name)

    async def message(self, event):
        user = await current_socket_user(self.scope)
        if user is None:
            # A rotated session may already have a valid replacement browser cookie.
            await self.close(code=1012)
            return
        if not await user_can_access_report_finding_async(self.finding_id, user):
            await self.close(code=4403)
            return
        message = event["message"]
        await self.send(text_data=json.dumps({"message": message}))
