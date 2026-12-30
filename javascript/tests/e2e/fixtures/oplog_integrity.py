"""Local Compose fixture for the browser oplog consistency tests."""
import json
from importlib import import_module

from django.conf import settings
from django.db import transaction
from django.test import Client as SessionClient
from django.urls import reverse
from django.utils import timezone

from ghostwriter.factories import (
    ClientFactory, OplogEntryFactory, OplogFactory, ProjectAssignmentFactory, ProjectFactory, ProjectRoleFactory,
    ProjectTypeFactory, UserFactory,
)
from ghostwriter.oplog.models import Oplog, OplogEntry
from ghostwriter.rolodex.models import Client, Project, ProjectAssignment, ProjectRole, ProjectType
from ghostwriter.users.models import User


@transaction.atomic
def fixture(action, name, cookie=None):
    if action == "setup-oplog":
        user = UserFactory(username=name, email=f"{name}@example.invalid")
        client = ClientFactory(name=name)
        project = ProjectFactory(codename=name, client=client, operator=user, slack_channel="",
                                 project_type=ProjectTypeFactory(project_type=name))
        ProjectAssignmentFactory(project=project, operator=user, role=ProjectRoleFactory(project_role=name, position=None))
        log = OplogFactory(project=project)
        path = reverse("oplog:oplog_entries", args=[log.pk])
        session = SessionClient()
        session.force_login(user)
        return dict(path=path, cookieName=settings.SESSION_COOKIE_NAME,
                    cookie=session.session.session_key)
    if action == "seed-pages":
        log = Oplog.objects.get(project__codename=name)
        now = timezone.now()
        rows = OplogEntry.objects.bulk_create([
            OplogEntry(oplog_id=log, start_date=now, end_date=now, operator_name=name) for _ in range(101)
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
    if action == "create-entry":
        log = Oplog.objects.get(project__codename=name)
        OplogEntryFactory(oplog_id=log, operator_name=name)
    if action == "create-recording-entry":
        log = Oplog.objects.get(project__codename=name)
        return OplogEntryFactory(oplog_id=log, operator_name="Recording test").pk
    if action == "cleanup":
        import_module(settings.SESSION_ENGINE).SessionStore().delete(cookie)
        Project.objects.filter(codename=name).delete()
        Client.objects.filter(name=name).delete()
        ProjectRole.objects.get(project_role=name).delete()
        ProjectType.objects.filter(project_type=name).delete()
        User.objects.filter(username=name).delete()
    return None
