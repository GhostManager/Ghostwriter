"""Local Compose fixture for the Chromium WebSocket reconnect tests."""
from importlib import import_module

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction
from django.test import Client as SessionClient
from django.urls import reverse

from ghostwriter.factories import (
    ClientFactory, OplogEntryFactory, OplogFactory, ProjectAssignmentFactory, ProjectFactory, ProjectRoleFactory,
    ProjectTypeFactory, ReportFactory, UserFactory,
)
from ghostwriter.oplog.models import Oplog
from ghostwriter.rolodex.models import Client, Project, ProjectAssignment, ProjectRole, ProjectType
from ghostwriter.users.models import User


@transaction.atomic
def fixture(action, name, cookie=None):
    if action in ("setup-report", "setup-oplog"):
        user = UserFactory(username=name, email=f"{name}@example.invalid")
        client = ClientFactory(name=name)
        project = ProjectFactory(codename=name, client=client, operator=user, slack_channel="",
                                 project_type=ProjectTypeFactory(project_type=name))
        ProjectAssignmentFactory(project=project, operator=user, role=ProjectRoleFactory(project_role=name, position=None))
        if action == "setup-report":
            report = ReportFactory(project=project, created_by=user, docx_template=None, pptx_template=None)
            path = reverse("reporting:report_detail", args=[report.pk])
            socket = f"/ws/reports/{report.pk}/"
        else:
            log = OplogFactory(project=project)
            path = reverse("oplog:oplog_entries", args=[log.pk])
            socket = f"/ws/oplog/{log.pk}/entries"
        session = SessionClient()
        session.force_login(user)
        return dict(path=path, socket=socket, cookieName=settings.SESSION_COOKIE_NAME,
                    cookie=session.session.session_key)
    if action == "create-entry":
        log = Oplog.objects.get(project__codename=name)
        OplogEntryFactory(oplog_id=log, operator_name=name)
    if action == "publish":
        report = Project.objects.get(codename=name).report_set.get()
        async_to_sync(get_channel_layer().group_send)(
            f"report_{report.pk}",
            {"type": "status_update", "message": {"status": "success", "probe": name}},
        )
    if action == "revoke":
        deleted, _ = ProjectAssignment.objects.filter(project__codename=name, operator__username=name).delete()
        assert deleted == 1
    if action == "cleanup":
        import_module(settings.SESSION_ENGINE).SessionStore().delete(cookie)
        Project.objects.filter(codename=name).delete()
        Client.objects.filter(name=name).delete()
        ProjectRole.objects.get(project_role=name).delete()
        ProjectType.objects.filter(project_type=name).delete()
        User.objects.filter(username=name).delete()
    return None
