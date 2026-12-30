"""Local Compose fixture for the browser WebSocket reconnect tests."""
import json
from datetime import timedelta
from importlib import import_module

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction
from django.test import Client as SessionClient
from django.urls import reverse
from django.utils import timezone

from ghostwriter.factories import (
    ClientFactory, OplogEntryFactory, OplogFactory, ProjectAssignmentFactory, ProjectFactory, ProjectRoleFactory,
    ProjectTypeFactory, ReportFactory, UserFactory,
)
from ghostwriter.oplog.models import Oplog, OplogEntry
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
    if action in ("seed-pages", "seed-three-pages"):
        log = Oplog.objects.get(project__codename=name)
        now = timezone.now()
        rows = OplogEntry.objects.bulk_create([
            OplogEntry(oplog_id=log, start_date=now, end_date=now, operator_name=name) for _ in range(201 if action == "seed-three-pages" else 101)
        ])
        # PK breaks the date tie. The lowest PK starts on the second page.
        return {"unseen": rows[0].pk, "boundary": rows[1].pk, "newest": rows[-1].pk}
    if action == "sanitize-dates":
        log = Oplog.objects.get(project__codename=name)
        manager = User.objects.get(username=name)
        manager.role = "manager"
        manager.save(update_fields=["role"])
        client = SessionClient()
        client.force_login(manager)
        response = client.post(reverse("oplog:ajax_oplog_sanitize", args=[log.pk]),
                               {"fields": json.dumps([{"name": "start_date"}])}, HTTP_HOST="localhost")
        assert response.json()["result"] == "success", response.content
        assert not log.entries.filter(start_date__isnull=False).exists()
    if action == "deliver-edited-entry":
        entry = OplogEntry.objects.get(oplog_id__project__codename=name)
        row = OplogEntry.objects.filter(pk=entry.pk)
        row.update(description='<p onclick="unsafe()">Reviewed description</p>',
                   comments='<p onclick="unsafe()">Reviewed comment</p>')
        fixture("sanitize-dates", name)
        row.update(operator_name="Callback verified")
        response = SessionClient().post(
            reverse("api:graphql_oplogentry_update_event"),
            data={"event": {"data": {"old": {}, "new": {"id": entry.pk}}}},
            content_type="application/json", HTTP_HOST="localhost",
            HTTP_HASURA_ACTION_SECRET=settings.HASURA_ACTION_SECRET,
        )
        assert response.status_code == 200
        return row.values("start_date", "description", "comments").get()
    if action == "delete-newest":
        OplogEntry.objects.filter(oplog_id__project__codename=name).latest("pk").delete()
    if action == "move-page-boundary":
        entry = OplogEntry.objects.filter(oplog_id__project__codename=name).order_by("pk")[1]
        entry.start_date -= timedelta(days=1)
        entry.operator_name = "Moved boundary"
        entry.save()
    if action == "create-entry":
        log = Oplog.objects.get(project__codename=name)
        OplogEntryFactory(oplog_id=log, operator_name=name)
    if action == "create-recording-entry":
        log = Oplog.objects.get(project__codename=name)
        return OplogEntryFactory(oplog_id=log, operator_name="Recording test").pk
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
