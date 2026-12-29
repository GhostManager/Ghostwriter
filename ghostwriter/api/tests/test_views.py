# Standard Libraries
import base64
import copy
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from http import HTTPStatus
from threading import Barrier
from unittest.mock import AsyncMock, patch

# Django Imports
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core.files.base import ContentFile
from django.db import close_old_connections, connection
from django.http import JsonResponse
from django.test import (
    Client,
    RequestFactory,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.html import format_html
from django.utils.http import http_date, parse_http_date

# 3rd Party Libraries
import factory
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret

# Ghostwriter Libraries
from ghostwriter.api import utils
from ghostwriter.api.models import (
    APIKey,
    ServicePrincipal,
    ServiceToken,
    ServiceTokenPermission,
    ServiceTokenPreset,
    ServiceTokenProjectScope,
    UserSession,
)
from ghostwriter.api.views import HasuraActionView, JwtRequiredMixin
from ghostwriter.commandcenter.models import GeneralConfiguration
from ghostwriter.factories import (
    ActivityTypeFactory,
    BlankReportFindingLinkFactory,
    ClientFactory,
    ClientInviteFactory,
    DomainFactory,
    DomainStatusFactory,
    EvidenceFactory,
    ExtraFieldModelFactory,
    ExtraFieldSpecFactory,
    FindingFactory,
    HistoryFactory,
    MgrFactory,
    OplogEntryFactory,
    OplogEntryRecordingFactory,
    OplogFactory,
    ProjectAssignmentFactory,
    ProjectContactFactory,
    ProjectFactory,
    ProjectInviteFactory,
    ProjectObjectiveFactory,
    ProjectSubtaskFactory,
    ReportFactory,
    ReportFindingLinkFactory,
    ReportTemplateFactory,
    ServerHistoryFactory,
    ServerRoleFactory,
    ServerStatusFactory,
    SeverityFactory,
    StaticServerFactory,
    UserFactory,
)
from ghostwriter.modules.reportwriter import jinja_string_literal, prepare_jinja2_env
from ghostwriter.oplog.utils import (
    CAST_GZIP_TOO_LARGE_UPLOAD_MESSAGE,
    get_cast_decompressed_bytes,
)
from ghostwriter.reporting.models import Evidence

logging.disable(logging.CRITICAL)

PASSWORD = "SuperNaturalReporting!"

ACTION_SECRET = settings.HASURA_ACTION_SECRET

User = get_user_model()


def generate_user_jwt(user):
    return UserSession.objects.create_token(user)[1:]


def create_project_read_service_token(user, project):
    ProjectAssignmentFactory(project=project, operator=user)
    service_principal = ServicePrincipal.objects.create(
        name=f"Project Reader {project.pk}",
        created_by=user,
    )
    _, token = ServiceToken.objects.create_token(
        name=f"Project Read {project.pk}",
        created_by=user,
        service_principal=service_principal,
        permissions=ServiceToken.build_permissions_for_preset(
            ServiceTokenPreset.PROJECT_READ,
            project_id=project.id,
        ),
    )
    return token


def create_oplog_read_service_token(user, oplog):
    ProjectAssignmentFactory(project=oplog.project, operator=user)
    service_principal = ServicePrincipal.objects.create(
        name=f"Oplog Reader {oplog.pk}",
        created_by=user,
    )
    _, token = ServiceToken.objects.create_token(
        name=f"Oplog Read {oplog.pk}",
        created_by=user,
        service_principal=service_principal,
        permissions=[
            {
                "resource_type": ServiceTokenPermission.ResourceType.OPLOG,
                "resource_id": oplog.id,
                "action": ServiceTokenPermission.Action.READ,
            }
        ],
    )
    return token


def create_oplog_rw_service_token(user, oplog):
    ProjectAssignmentFactory(project=oplog.project, operator=user)
    service_principal = ServicePrincipal.objects.create(
        name=f"Oplog Writer {oplog.pk}",
        created_by=user,
    )
    _, token = ServiceToken.objects.create_token(
        name=f"Oplog Read/Write {oplog.pk}",
        created_by=user,
        service_principal=service_principal,
        permissions=ServiceToken.build_permissions_for_preset(
            ServiceTokenPreset.OPLOG_RW,
            oplog_id=oplog.id,
        ),
    )
    return token


# Tests related to authentication in custom CBVs


class HasuraViewTests(TestCase):
    """
    Collection of tests for :view:`api:HasuraView` and
    :view:`api:HasuraActionView` custom CBVs.
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.inactive_user = UserFactory(password=PASSWORD, is_active=False)
        cls.uri = reverse("api:graphql_test")
        # Create valid and invalid JWTs for testing
        yesterday = timezone.now() - timedelta(days=1)
        cls.user_token_obj, cls.user_token = APIKey.objects.create_token(
            user=cls.user, name="Valid Token"
        )
        cls.inactive_token_obj, cls.inactive_token = APIKey.objects.create_token(
            user=cls.inactive_user, name="Inactive User Token"
        )
        cls.expired_token_obj, cls.expired_token = APIKey.objects.create_token(
            user=cls.inactive_user, name="Expired Token", expiry_date=yesterday
        )
        cls.revoked_token_obj, cls.revoked_token = APIKey.objects.create_token(
            user=cls.inactive_user, name="Revoked Token", revoked=True
        )
        cls.project = ProjectFactory()
        cls.other_project = ProjectFactory()
        ProjectAssignmentFactory(project=cls.project, operator=cls.user)
        ProjectAssignmentFactory(project=cls.other_project, operator=cls.user)
        cls.service_principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=cls.user
        )
        cls.service_token_obj, cls.service_token = ServiceToken.objects.create_token(
            name="Project Read Service Token",
            created_by=cls.user,
            service_principal=cls.service_principal,
            permissions=[
                {
                    "resource_type": ServiceTokenPermission.ResourceType.PROJECT,
                    "resource_id": cls.project.id,
                    "action": ServiceTokenPermission.Action.READ,
                }
            ],
        )
        # Test data set as required inputs for the test view
        cls.data = {
            "input": {"id": 1, "function": "test_func", "args": {"arg1": "test"}}
        }

    def setUp(self):
        self.client = Client()
        self.request_factory = RequestFactory()

    def test_action_with_valid_jwt(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_action_rejects_revoked_user_session_jwt(self):
        session, _, token = UserSession.objects.create_token(self.user)
        session.revoke(revoked_by=self.user)
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_rejects_legacy_short_lived_user_jwt(self):
        _, token = utils.generate_jwt(self.user, token_type=utils.LEGACY_JWT_TYPE)
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_rejects_collab_jwt(self):
        _, token = utils.generate_jwt(self.user, token_type=utils.COLLAB_JWT_TYPE)
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_rejects_untracked_long_lived_legacy_jwt(self):
        _, token = utils.generate_jwt(
            self.user,
            exp=timezone.now() + timedelta(days=7),
            token_type=utils.LEGACY_JWT_TYPE,
        )
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_rejects_legacy_stored_api_token(self):
        token_obj, _ = APIKey.objects.create_token(
            user=self.user,
            name="Legacy API Token",
            expiry_date=timezone.now() + timedelta(days=7),
        )
        _, token = utils.generate_jwt(
            self.user,
            exp=timezone.now() + timedelta(days=7),
            token_type=utils.LEGACY_JWT_TYPE,
        )
        token_obj.token = token
        token_obj.save(update_fields=["token"])

        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_with_expired_api_token(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.expired_token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_with_revoked_api_token(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.revoked_token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_with_inactive_user_api_token(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.inactive_token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_requires_correct_secret(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": "wrong",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_action_requires_secret(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 403)
        result = {
            "message": "Unauthorized access method",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_action_requires_all_input(self):
        _, token = generate_user_jwt(self.user)
        # Test with no data
        response = self.client.post(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "Missing all required inputs",
            "extensions": {
                "code": "InvalidRequestBody",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)
        # Test with incomplete data
        response = self.client.post(
            self.uri,
            data={
                "input": {
                    "id": 1,
                }
            },
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "Missing one or more required inputs",
            "extensions": {
                "code": "InvalidRequestBody",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_action_with_invalid_json_input(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data="Not JSON",
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_action_requires_jwt(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "No ``Authorization`` header found",
            "extensions": {
                "code": "AuthenticationMissing",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_action_with_valid_jwt_and_inactive_user(self):
        _, token = generate_user_jwt(self.user)
        self.user.is_active = False
        self.user.save()
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)
        self.user.is_active = True
        self.user.save()

    def test_action_with_invalid_jwt(self):
        token = "GARBAGE!"
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_with_valid_tracked_token(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.user_token}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_action_with_valid_tracked_token_and_inactive_user(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.inactive_token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_with_expired_tracked_token(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.expired_token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_with_revoked_tracked_token(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.revoked_token}",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_action_with_service_token_is_denied_by_default(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {self.service_token}",
            },
        )
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        result = {
            "message": "This service token is not authorized for this action",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_service_token_action_authorization_uses_token_permissions(self):
        class ProjectReadServiceAction(JwtRequiredMixin, HasuraActionView):
            required_inputs = ["projectId"]

            def get_service_token_permission_requirements(self):
                return (
                    {
                        "resource_type": ServiceTokenPermission.ResourceType.PROJECT,
                        "resource_id": self.input["projectId"],
                        "action": ServiceTokenPermission.Action.READ,
                    },
                )

            def post(self, request, *args, **kwargs):
                return JsonResponse({"result": "success"}, status=self.status)

        view = ProjectReadServiceAction.as_view()
        request = self.request_factory.post(
            "/project-read-service-action",
            data=json.dumps({"input": {"projectId": self.project.id}}),
            content_type="application/json",
            HTTP_HASURA_ACTION_SECRET=f"{ACTION_SECRET}",
            HTTP_AUTHORIZATION=f"Bearer {self.service_token}",
        )
        response = view(request)
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(force_str(response.content), {"result": "success"})

        request = self.request_factory.post(
            "/project-read-service-action",
            data=json.dumps({"input": {"projectId": self.other_project.id}}),
            content_type="application/json",
            HTTP_HASURA_ACTION_SECRET=f"{ACTION_SECRET}",
            HTTP_AUTHORIZATION=f"Bearer {self.service_token}",
        )
        response = view(request)
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)

    def test_service_token_any_project_read_requirement_uses_current_access(self):
        project = ProjectFactory()
        assignment = ProjectAssignmentFactory(project=project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Project Reader Current Access", created_by=self.user
        )
        token_obj, _ = ServiceToken.objects.create_token(
            name="Project Read Current Access Token",
            created_by=self.user,
            service_principal=principal,
            permissions=ServiceToken.build_permissions_for_preset(
                ServiceTokenPreset.PROJECT_READ,
                project_id=project.id,
            ),
        )
        view = HasuraActionView()
        view.service_token_obj = token_obj

        self.assertTrue(view.service_token_has_project_read_grant())

        assignment.delete()
        view = HasuraActionView()
        view.service_token_obj = token_obj

        self.assertFalse(view.service_token_has_project_read_grant())

    def test_action_with_incomplete_header(self):
        result = {
            "message": "No ``Authorization`` header found",
            "extensions": {
                "code": "AuthenticationMissing",
            },
        }

        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": "",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(force_str(response.content), result)

        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{"HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(force_str(response.content), result)


class HasuraEventViewTests(TestCase):
    """Collection of tests for the :view:`api:HasuraEventView` custom CBV."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_event_test")
        cls.data = {
            "event": {
                "data": {
                    "new": {},
                    "old": {},
                },
            }
        }

    def setUp(self):
        self.client = Client()

    def test_event_with_valid_input(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_action_requires_secret(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        result = {
            "message": "Unauthorized access method",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_requires_correct_secret(self):
        response = self.client.post(
            self.uri,
            data=self.data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": "wrong",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_with_invalid_json(self):
        response = self.client.post(
            self.uri,
            data="Not JSON",
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "Missing event data",
            "extensions": {
                "code": "InvalidRequestBody",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)


# Tests related to the authentication webhook


class HasuraWebhookTests(TestCase):
    """Collection of tests for :view:`api:GraphqlAuthenticationWebhook`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_webhook")
        cls.public_data = {
            "X-Hasura-Role": "public",
            "X-Hasura-User-Id": "-1",
            "X-Hasura-User-Name": "anonymous",
        }

    def setUp(self):
        self.client = Client()

    def assert_webhook_principal(self, response, expected):
        principal = response.json()
        expiry = parse_http_date(principal.pop("Expires"))
        now = timezone.now().timestamp()
        self.assertGreater(expiry, now)
        self.assertLessEqual(expiry, now + 30)
        self.assertEqual(principal, expected)

    def test_socket_authorization_cannot_outlive_credential(self):
        expires = timezone.now() + timedelta(seconds=10)
        _, _, jwt = UserSession.objects.create_token(self.user, expires_at=expires)
        _, key = APIKey.objects.create_token(user=self.user, name="short", expiry_date=expires)
        principal = ServicePrincipal.objects.create(name="Short-lived service", created_by=self.user)
        _, service_token = ServiceToken.objects.create_token(
            name="short", created_by=self.user, service_principal=principal, expiry_date=expires
        )
        for label, token in (("login JWT", jwt), ("API key", key), ("service token", service_token)):
            with self.subTest(token_type=label):
                response = self.client.get(self.uri, HTTP_AUTHORIZATION=f"Bearer {token}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["Expires"], http_date(expires.timestamp()))

    def test_socket_authorization_honors_shortened_session(self):
        session, _, token = UserSession.objects.create_token(self.user)
        session.expires_at = timezone.now() + timedelta(seconds=10)
        session.save(update_fields=["expires_at"])
        response = self.client.get(self.uri, HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["Expires"], http_date(session.expires_at.timestamp()))

    def test_graphql_webhook_with_valid_jwt(self):
        _, token = generate_user_jwt(self.user)
        data = {
            "X-Hasura-Role": f"{self.user.role}",
            "X-Hasura-User-Id": f"{self.user.id}",
            "X-Hasura-User-Name": f"{self.user.username}",
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_with_collab_jwt_uses_collab_role(self):
        _, token = utils.generate_jwt(
            self.user,
            token_type=utils.COLLAB_JWT_TYPE,
            extra_claims={
                utils.COLLAB_MODEL_CLAIM: "report_finding_link",
                utils.COLLAB_OBJECT_ID_CLAIM: 101,
                utils.COLLAB_REPORT_ID_CLAIM: 202,
                utils.COLLAB_FINDING_ID_CLAIM: 101,
            },
        )
        data = {
            "X-Hasura-Role": "collab",
            "X-Hasura-User-Id": f"{self.user.id}",
            "X-Hasura-User-Name": f"{self.user.username}",
            "X-Hasura-Collab-Model": "report_finding_link",
            "X-Hasura-Collab-Object-Id": "101",
            "X-Hasura-Collab-Report-Id": "202",
            "X-Hasura-Collab-Finding-Id": "101",
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_defaults_missing_collab_ids_to_negative_one(self):
        _, token = utils.generate_jwt(self.user, token_type=utils.COLLAB_JWT_TYPE)
        data = {
            "X-Hasura-Role": "collab",
            "X-Hasura-User-Id": f"{self.user.id}",
            "X-Hasura-User-Name": f"{self.user.username}",
            "X-Hasura-Collab-Model": "",
            "X-Hasura-Collab-Object-Id": "-1",
            "X-Hasura-Collab-Report-Id": "-1",
            "X-Hasura-Collab-Finding-Id": "-1",
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_with_valid_service_token(self):
        oplog = OplogFactory()
        ProjectAssignmentFactory(project=oplog.project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Mythic Sync", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Service Token",
            created_by=self.user,
            service_principal=principal,
            permissions=[
                {
                    "resource_type": "oplog",
                    "resource_id": oplog.id,
                    "action": ServiceTokenPermission.Action.READ,
                },
                {
                    "resource_type": "oplog",
                    "resource_id": oplog.id,
                    "action": ServiceTokenPermission.Action.CREATE,
                },
                {
                    "resource_type": "oplog",
                    "resource_id": oplog.id,
                    "action": ServiceTokenPermission.Action.UPDATE,
                },
                {
                    "resource_type": "oplog",
                    "resource_id": oplog.id,
                    "action": ServiceTokenPermission.Action.DELETE,
                },
            ],
        )
        data = {
            "X-Hasura-Role": "service",
            "X-Hasura-User-Name": principal.name,
            "X-Hasura-Service-Principal-Id": f"{principal.id}",
            "X-Hasura-Service-Token-Id": f"{token_obj.id}",
            "X-Hasura-Read-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Create-OplogEntry-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Update-OplogEntry-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Delete-OplogEntry-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Principal-Type": "service",
            "X-Hasura-Service-Token-Preset": ServiceTokenPreset.OPLOG_RW,
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_throttles_api_token_last_used_at(self):
        token_obj, token = APIKey.objects.create_token(
            user=self.user, name="Usage Token"
        )

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        token_obj.refresh_from_db()
        first_used_at = token_obj.last_used_at
        self.assertIsNotNone(first_used_at)

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        token_obj.refresh_from_db()
        self.assertEqual(token_obj.last_used_at, first_used_at)

    def test_graphql_webhook_with_project_read_service_token(self):
        project = ProjectFactory()
        ProjectAssignmentFactory(project=project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Project Read Token",
            created_by=self.user,
            service_principal=principal,
            permissions=[
                {
                    "resource_type": "project",
                    "resource_id": project.id,
                    "action": ServiceTokenPermission.Action.READ,
                },
            ],
        )
        data = {
            "X-Hasura-Role": "service",
            "X-Hasura-User-Name": principal.name,
            "X-Hasura-Service-Principal-Id": f"{principal.id}",
            "X-Hasura-Service-Token-Id": f"{token_obj.id}",
            "X-Hasura-Read-Oplog-Id": "-1",
            "X-Hasura-Create-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Update-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Delete-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Principal-Type": "service",
            "X-Hasura-Service-Token-Preset": ServiceTokenPreset.PROJECT_READ,
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_with_multi_project_read_service_token(self):
        project = ProjectFactory()
        other_project = ProjectFactory()
        ProjectAssignmentFactory(project=project, operator=self.user)
        ProjectAssignmentFactory(project=other_project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=self.user
        )
        permissions = ServiceToken.build_permissions_for_preset(
            ServiceTokenPreset.PROJECT_READ,
            project_ids=[project.id, other_project.id],
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Multi-Project Read Token",
            created_by=self.user,
            service_principal=principal,
            permissions=permissions,
        )
        data = {
            "X-Hasura-Role": "service",
            "X-Hasura-User-Name": principal.name,
            "X-Hasura-Service-Principal-Id": f"{principal.id}",
            "X-Hasura-Service-Token-Id": f"{token_obj.id}",
            "X-Hasura-Read-Oplog-Id": "-1",
            "X-Hasura-Create-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Update-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Delete-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Principal-Type": "service",
            "X-Hasura-Service-Token-Preset": ServiceTokenPreset.PROJECT_READ,
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_with_all_accessible_project_read_service_token(self):
        project = ProjectFactory()
        future_project = ProjectFactory()
        inaccessible_project = ProjectFactory()
        ProjectAssignmentFactory(project=project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="All Accessible Projects Read Token",
            created_by=self.user,
            service_principal=principal,
            permissions=ServiceToken.build_permissions_for_preset(
                ServiceTokenPreset.PROJECT_READ,
                all_accessible_projects=True,
            ),
        )

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        first_response_data = json.loads(force_str(response.content))
        self.assertEqual(first_response_data["X-Hasura-Role"], "service")
        self.assertNotIn("X-Hasura-Read-Project-Ids", first_response_data)
        self.assertEqual(token_obj.get_current_project_read_ids(), [project.id])

        ProjectAssignmentFactory(project=future_project, operator=self.user)
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        second_response_data = json.loads(force_str(response.content))
        self.assertNotIn("X-Hasura-Read-Project-Ids", second_response_data)
        self.assertEqual(
            token_obj.get_current_project_read_ids(),
            sorted([project.id, future_project.id]),
        )
        self.assertNotIn(
            inaccessible_project.id,
            token_obj.get_current_project_read_ids(),
        )

    def test_graphql_webhook_throttles_service_token_last_used_at(self):
        project = ProjectFactory()
        ProjectAssignmentFactory(project=project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Project Read Token",
            created_by=self.user,
            service_principal=principal,
            permissions=[
                {
                    "resource_type": "project",
                    "resource_id": project.id,
                    "action": ServiceTokenPermission.Action.READ,
                },
            ],
        )

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        token_obj.refresh_from_db()
        first_used_at = token_obj.last_used_at
        self.assertIsNotNone(first_used_at)

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        token_obj.refresh_from_db()
        self.assertEqual(token_obj.last_used_at, first_used_at)

    def test_graphql_webhook_revokes_service_token_for_inactive_creator(self):
        project = ProjectFactory()
        ProjectAssignmentFactory(project=project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Project Read Token",
            created_by=self.user,
            service_principal=principal,
            permissions=ServiceToken.build_permissions_for_preset(
                ServiceTokenPreset.PROJECT_READ,
                project_id=project.id,
            ),
        )
        self.user.is_active = False
        self.user.save()

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)
        token_obj.refresh_from_db()
        principal.refresh_from_db()
        self.assertTrue(token_obj.revoked)
        self.assertFalse(principal.active)

    def test_graphql_webhook_revokes_service_token_for_stale_project_scope(self):
        project = ProjectFactory()
        assignment = ProjectAssignmentFactory(project=project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Project Read Token",
            created_by=self.user,
            service_principal=principal,
            permissions=ServiceToken.build_permissions_for_preset(
                ServiceTokenPreset.PROJECT_READ,
                project_id=project.id,
            ),
        )
        assignment.delete()

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)
        token_obj.refresh_from_db()
        self.assertTrue(token_obj.revoked)

    def test_graphql_webhook_prunes_stale_project_from_multi_project_scope(self):
        project = ProjectFactory()
        stale_project = ProjectFactory()
        ProjectAssignmentFactory(project=project, operator=self.user)
        stale_assignment = ProjectAssignmentFactory(
            project=stale_project, operator=self.user
        )
        principal = ServicePrincipal.objects.create(
            name="Project Reader", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Multi-Project Read Token",
            created_by=self.user,
            service_principal=principal,
            permissions=ServiceToken.build_permissions_for_preset(
                ServiceTokenPreset.PROJECT_READ,
                project_ids=[project.id, stale_project.id],
            ),
        )
        stale_assignment.delete()

        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        response_data = json.loads(force_str(response.content))
        self.assertNotIn("X-Hasura-Read-Project-Ids", response_data)
        token_obj.refresh_from_db()
        self.assertFalse(token_obj.revoked)
        self.assertEqual(token_obj.get_allowed_project_ids(), [project.id])

    def test_graphql_webhook_with_oplog_read_service_token_only_emits_read_scope(self):
        oplog = OplogFactory()
        ProjectAssignmentFactory(project=oplog.project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Custom Service", created_by=self.user
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Read-Only Oplog Token",
            created_by=self.user,
            service_principal=principal,
            permissions=[
                {
                    "resource_type": "oplog",
                    "resource_id": oplog.id,
                    "action": ServiceTokenPermission.Action.READ,
                },
            ],
        )
        data = {
            "X-Hasura-Role": "service",
            "X-Hasura-User-Name": principal.name,
            "X-Hasura-Service-Principal-Id": f"{principal.id}",
            "X-Hasura-Service-Token-Id": f"{token_obj.id}",
            "X-Hasura-Read-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Create-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Update-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Delete-OplogEntry-Oplog-Id": "-1",
            "X-Hasura-Principal-Type": "service",
            "X-Hasura-Service-Token-Preset": ServiceTokenPreset.CUSTOM,
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_with_mixed_service_token_emits_action_specific_scope(self):
        oplog = OplogFactory()
        project = ProjectFactory()
        ProjectAssignmentFactory(project=oplog.project, operator=self.user)
        ProjectAssignmentFactory(project=project, operator=self.user)
        principal = ServicePrincipal.objects.create(
            name="Mixed Service", created_by=self.user
        )
        permissions = ServiceToken.build_permissions_for_preset(
            ServiceTokenPreset.OPLOG_RW,
            oplog_id=oplog.id,
        )
        permissions.extend(
            ServiceToken.build_permissions_for_preset(
                ServiceTokenPreset.PROJECT_READ,
                project_id=project.id,
            )
        )
        token_obj, token = ServiceToken.objects.create_token(
            name="Mixed Service Token",
            created_by=self.user,
            service_principal=principal,
            permissions=permissions,
        )
        data = {
            "X-Hasura-Role": "service",
            "X-Hasura-User-Name": principal.name,
            "X-Hasura-Service-Principal-Id": f"{principal.id}",
            "X-Hasura-Service-Token-Id": f"{token_obj.id}",
            "X-Hasura-Read-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Create-OplogEntry-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Update-OplogEntry-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Delete-OplogEntry-Oplog-Id": f"{oplog.id}",
            "X-Hasura-Principal-Type": "service",
            "X-Hasura-Service-Token-Preset": ServiceTokenPreset.CUSTOM,
        }
        response = self.client.get(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assert_webhook_principal(response, data)

    def test_graphql_webhook_without_jwt(self):
        response = self.client.get(
            self.uri,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(force_str(response.content), self.public_data)


# Tests related to Hasura Actions


class HasuraLoginTests(TestCase):
    """Collection of tests for :view:`api:graphql_login`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)

        cls.user_mfa = UserFactory(password=PASSWORD)
        cls.user_webauthn = UserFactory(password=PASSWORD)
        cls.user_mfa_required = UserFactory(password=PASSWORD, require_mfa=True)
        secret = generate_totp_secret()
        TOTP.activate(cls.user_mfa, secret)
        Authenticator.objects.create(
            user=cls.user_webauthn,
            type=Authenticator.Type.WEBAUTHN,
            data={"credential_id": "test_credential_id"},
        )

        cls.uri = reverse("api:graphql_login")

    def setUp(self):
        self.client = Client()

    def test_graphql_login(self):
        data = {
            "input": {"username": f"{self.user.username}", "password": f"{PASSWORD}"}
        }
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)
        # Test bypasses Hasura so the ``["data"]["login"]`` keys are not present
        token = response.json()["token"]
        payload = utils.jwt_decode_no_verification(token)
        self.assertTrue(token)
        self.assertEqual(utils.get_jwt_type(token), utils.USER_JWT_TYPE)
        self.assertIsInstance(response.json()["expires"], int)
        self.assertTrue(UserSession.objects.filter(identifier=payload["jti"]).exists())

    def test_graphql_login_with_invalid_credentials(self):
        data = {
            "input": {
                "username": f"{self.user.username}",
                "password": "Not the Password",
            }
        }
        result = {
            "message": "Invalid credentials",
            "extensions": {
                "code": "InvalidCredentials",
            },
        }
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_login_with_mfa(self):
        result = {
            "message": "Login and generate a token from your user profile",
            "extensions": {
                "code": "MFARequired",
            },
        }

        data = {
            "input": {
                "username": f"{self.user_mfa.username}",
                "password": f"{PASSWORD}",
            }
        }
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertJSONEqual(force_str(response.content), result)

        data = {
            "input": {
                "username": f"{self.user_webauthn.username}",
                "password": f"{PASSWORD}",
            }
        }
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertJSONEqual(force_str(response.content), result)

        data = {
            "input": {
                "username": f"{self.user_mfa_required.username}",
                "password": f"{PASSWORD}",
            }
        }
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertJSONEqual(force_str(response.content), result)


class HasuraWhoamiTests(TestCase):
    """Collection of tests for :view:`api:GraphqlWhoami`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_whoami")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_graphql_whoami(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        # Test bypasses Hasura so the ``["data"]["whoami"]`` keys are not present
        self.assertEqual(response.json()["username"], self.user.username)

    def test_graphql_whoami_with_tracked_token(self):
        user_token_obj, user_token = APIKey.objects.create_token(
            user=self.user, name="Valid Token"
        )
        response = self.client.post(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {user_token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        # Test bypasses Hasura so the ``["data"]["whoami"]`` keys are not present
        self.assertEqual(response.json()["username"], self.user.username)

    def test_graphql_whoami_with_service_token(self):
        service_principal = ServicePrincipal.objects.create(
            name="Automation Principal",
            created_by=self.user,
        )
        _, service_token = ServiceToken.objects.create_token(
            name="Automation Token",
            created_by=self.user,
            service_principal=service_principal,
            permissions=[],
        )
        response = self.client.post(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {service_token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["username"], service_principal.name)
        self.assertEqual(response.json()["role"], "service")


class HasuraGenerateReportTests(TestCase):
    """Collection of tests for :view:`api:GraphqlGenerateReport`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.assignment = ProjectAssignmentFactory(operator=cls.user)
        cls.report = ReportFactory(project=cls.assignment.project)
        cls.other_report = ReportFactory()
        cls.uri = reverse("api:graphql_generate_report")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_graphql_generate_report(self):
        _, token = generate_user_jwt(self.user)
        data = {"input": {"id": self.report.pk}}
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_graphql_generate_report_with_project_service_token(self):
        token = create_project_read_service_token(self.user, self.report.project)
        data = {"input": {"id": self.report.pk}}
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )

        self.assertEqual(response.status_code, 200)

    def test_graphql_generate_report_with_project_service_token_without_scope(self):
        token = create_project_read_service_token(self.user, self.report.project)
        data = {"input": {"id": self.other_report.pk}}
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )

        self.assertEqual(response.status_code, 401)

    def test_graphql_generate_report_with_invalid_report(self):
        _, token = generate_user_jwt(self.user)
        data = {"input": {"id": 999}}
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

        result = {
            "message": "Unauthorized access",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_generate_report_without_access(self):
        _, token = generate_user_jwt(self.user)
        data = {"input": {"id": self.other_report.pk}}
        response = self.client.post(
            self.uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

        result = {
            "message": "Unauthorized access",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)


class HasuraCheckoutTests(TestCase):
    """
    Collection of tests for the ``HasuraCheckoutView`` class and the related
    :view:`api:GraphqlCheckoutDomain` and :view:`api:GraphqlCheckoutServer`.
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.activity = ActivityTypeFactory()
        cls.project = ProjectFactory()
        cls.other_project = ProjectFactory()
        cls.assignment = ProjectAssignmentFactory(
            operator=cls.user, project=cls.project
        )

        cls.domain_available = DomainStatusFactory(domain_status="Available")
        cls.domain_unavailable = DomainStatusFactory(domain_status="Unavailable")
        cls.domain = DomainFactory(domain_status=cls.domain_available)
        cls.unavailable_domain = DomainFactory(domain_status=cls.domain_unavailable)
        cls.expired_domain = DomainFactory(
            expiration=timezone.now() - timedelta(days=1),
            auto_renew=True,
            expired=False,
            domain_status=cls.domain_available,
        )

        cls.server_unavailable = ServerStatusFactory(server_status="Unavailable")
        cls.server = StaticServerFactory(server_status=ServerStatusFactory(server_status="Available"))
        cls.unavailable_server = StaticServerFactory(
            server_status=cls.server_unavailable
        )
        cls.server_role = ServerRoleFactory()

        cls.domain_uri = reverse("api:graphql_checkout_domain")
        cls.server_uri = reverse("api:graphql_checkout_server")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def generate_domain_data(
        self,
        project,
        domain,
        activity,
        start_date=date.today() - timedelta(days=1),
        end_date=date.today() + timedelta(days=1),
        description=None,
    ):
        return {
            "input": {
                "projectId": project,
                "domainId": domain,
                "activityTypeId": activity,
                "startDate": start_date,
                "endDate": end_date,
                "description": description,
            }
        }

    def generate_server_data(
        self,
        project,
        server,
        activity,
        server_role,
        start_date=date.today() - timedelta(days=1),
        end_date=date.today() + timedelta(days=1),
        description=None,
    ):
        return {
            "input": {
                "projectId": project,
                "serverId": server,
                "activityTypeId": activity,
                "serverRoleId": server_role,
                "startDate": start_date,
                "endDate": end_date,
                "description": description,
            }
        }

    def test_graphql_checkout_domain(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(
            self.project.pk, self.domain.pk, self.activity.pk
        )
        del data["input"]["description"]
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "result": "success",
            },
        )
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.domain_unavailable)

    def test_graphql_checkout_domain_rolls_back_when_domain_save_fails_validation(self):
        type(self.domain).objects.filter(pk=self.domain.pk).update(
            creation=date.today() + timedelta(days=2),
            expiration=date.today() + timedelta(days=1),
        )
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.domain_uri,
            data=self.generate_domain_data(self.project.pk, self.domain.pk, self.activity.pk),
            content_type="application/json",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

        self.assertEqual(response.status_code, 422)
        self.assertFalse(self.domain.history_set.exists())
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.domain_available)

    def test_graphql_checkout_server(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_server_data(
            self.project.pk, self.server.pk, self.activity.pk, self.server_role.pk
        )
        del data["input"]["description"]
        response = self.client.post(
            self.server_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "result": "success",
            },
        )
        self.server.refresh_from_db()
        self.assertEqual(self.server.server_status, self.server_unavailable)

    def test_graphql_rejects_reserved_server_and_past_checkout(self):
        _, token = generate_user_jwt(self.user)
        reserved = ServerStatusFactory(server_status="Reserved")
        for status, end, code in (
            (reserved, date.today(), "ServerUnavailable"),
            (self.server.server_status, date.today() - timedelta(days=1), "InvalidDates"),
        ):
            with self.subTest(code=code):
                self.server.server_status = status
                self.server.save()
                data = self.generate_server_data(self.project.pk, self.server.pk, self.activity.pk,
                                                 self.server_role.pk, start_date=end, end_date=end)
                response = self.client.post(self.server_uri, data=data, content_type="application/json",
                                            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                                            HTTP_AUTHORIZATION=f"Bearer {token}")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["extensions"]["code"], code)
                self.assertFalse(self.server.serverhistory_set.exists())

    def test_graphql_checkout_server_with_invalid_role(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_server_data(
            self.project.pk,
            self.server.pk,
            self.activity.pk,
            999,
            description="Test note",
        )
        response = self.client.post(
            self.server_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "Server Role Type does not exist",
            "extensions": {
                "code": "ServerRoleDoesNotExist",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_object_with_invalid_dates(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(
            self.project.pk,
            self.domain.pk,
            self.activity.pk,
            start_date=date.today() + timedelta(days=1),
            end_date=date.today() - timedelta(days=1),
        )
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "End date is before start date",
            "extensions": {
                "code": "InvalidDates",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

        data = self.generate_domain_data(
            self.project.pk,
            self.domain.pk,
            self.activity.pk,
            start_date="2022-0325",
            end_date=date.today() - timedelta(days=1),
        )
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "Invalid date values (must be YYYY-MM-DD)",
            "extensions": {
                "code": "InvalidDates",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_domain_checkout_cannot_end_in_the_past(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.domain_uri,
            data=self.generate_domain_data(
                self.project.pk,
                self.domain.pk,
                self.activity.pk,
                start_date=date.today() - timedelta(days=2),
                end_date=date.today() - timedelta(days=1),
            ),
            content_type="application/json",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(force_str(response.content), {
            "message": "A new domain checkout cannot end in the past.",
            "extensions": {"code": "InvalidDates"},
        })
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.domain_available)
        self.assertFalse(self.domain.history_set.exists())

    def test_graphql_checkout_invalid_object(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(self.project.pk, 999, self.activity.pk)
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "Domain does not exist",
            "extensions": {
                "code": "DomainDoesNotExist",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_invalid_activity(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(self.project.pk, self.domain.pk, 999)
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "Activity Type does not exist",
            "extensions": {
                "code": "ActivityTypeDoesNotExist",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_invalid_project(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(999, self.domain.pk, self.activity.pk)
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

        result = {
            "message": "Unauthorized access",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_rejects_completed_project(self):
        self.project.complete = True
        self.project.save(update_fields=["complete"])
        server_status_id = self.server.server_status_id
        _, token = generate_user_jwt(self.user)
        domain_data = self.generate_domain_data(self.project.pk, self.domain.pk, self.activity.pk)
        server_data = self.generate_server_data(
            self.project.pk, self.server.pk, self.activity.pk, self.server_role.pk
        )

        for uri, data in ((self.domain_uri, domain_data), (self.server_uri, server_data)):
            with self.subTest(uri=uri):
                response = self.client.post(
                    uri,
                    data=data,
                    content_type="application/json",
                    HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                    HTTP_AUTHORIZATION=f"Bearer {token}",
                )
                self.assertEqual(response.status_code, 400)
                self.assertJSONEqual(
                    response.content,
                    {
                        "message": "Cannot check out infrastructure to a completed project",
                        "extensions": {"code": "ProjectComplete"},
                    },
                )

        self.domain.refresh_from_db()
        self.server.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.domain_available)
        self.assertEqual(self.server.server_status_id, server_status_id)
        self.assertFalse(self.domain.history_set.exists())
        self.assertFalse(self.server.serverhistory_set.exists())

    def test_graphql_checkout_unavailable_domain(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(
            self.project.pk, self.unavailable_domain.pk, self.activity.pk
        )
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "Domain is unavailable",
            "extensions": {
                "code": "DomainUnavailable",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_unavailable_server(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_server_data(
            self.project.pk,
            self.unavailable_server.pk,
            self.activity.pk,
            self.server_role.pk,
        )
        response = self.client.post(
            self.server_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "Server is unavailable",
            "extensions": {
                "code": "ServerUnavailable",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_expired_domain(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(
            self.project.pk, self.expired_domain.pk, self.activity.pk
        )
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "Domain is expired",
            "extensions": {
                "code": "DomainExpired",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_registrar_locked_domain(self):
        self.domain.registrar_locked = True
        self.domain.save(update_fields=["registrar_locked"])
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(
            self.project.pk, self.domain.pk, self.activity.pk
        )
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

        result = {
            "message": "Domain is locked by its registrar",
            "extensions": {
                "code": "DomainLocked",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_without_project_access(self):
        _, token = generate_user_jwt(self.user)
        data = self.generate_domain_data(
            self.other_project.pk, self.domain.pk, self.activity.pk
        )
        response = self.client.post(
            self.domain_uri,
            data=data,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

        result = {
            "message": "Unauthorized access",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_checkout_requires_assignment_for_invitees_and_privileged_users(self):
        project = self.other_project
        ClientInviteFactory(client=project.client, user=self.user)
        ProjectInviteFactory(project=project, user=self.user)
        manager = UserFactory(role="manager")
        admin = UserFactory(role="admin")
        requests = (
            (self.domain_uri, self.generate_domain_data(project.pk, self.domain.pk, self.activity.pk)),
            (self.server_uri, self.generate_server_data(project.pk, self.server.pk, self.activity.pk, self.server_role.pk)),
        )
        for user in (self.user, manager, admin):
            _, token = generate_user_jwt(user)
            for url, data in requests:
                with self.subTest(role=user.role, endpoint=url):
                    response = self.client.post(
                        url,
                        data,
                        content_type="application/json",
                        HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                        HTTP_AUTHORIZATION=f"Bearer {token}",
                    )
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json()["extensions"]["code"], "Unauthorized")
        self.assertFalse(self.domain.history_set.exists())
        self.assertFalse(self.server.serverhistory_set.exists())

        ProjectAssignmentFactory(project=project, operator=manager)
        _, token = generate_user_jwt(manager)
        for url, data in requests:
            with self.subTest(endpoint=url):
                response = self.client.post(
                    url,
                    data,
                    content_type="application/json",
                    HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                    HTTP_AUTHORIZATION=f"Bearer {token}",
                )
                self.assertEqual(response.status_code, 200)


class ConcurrentServerCheckoutTests(TransactionTestCase):
    def test_web_and_graphql_cannot_reserve_the_same_server(self):
        user = UserFactory()
        project = ProjectFactory()
        ProjectAssignmentFactory(operator=user, project=project)
        available, _ = ServerStatusFactory._meta.model.objects.get_or_create(server_status="Available")
        server = StaticServerFactory(server_status=available)
        unavailable, _ = ServerStatusFactory._meta.model.objects.get_or_create(server_status="Unavailable")
        role = ServerRoleFactory()
        activity = ActivityTypeFactory()
        today = date.today()
        web_client = Client()
        web_client.force_login(user)
        _, token = generate_user_jwt(user)
        barrier = Barrier(2, timeout=10)

        def synchronize_checkout(execute, sql, params, many, context):
            if "FOR UPDATE" in sql and '"shepherd_staticserver"' in sql:
                barrier.wait()
            return execute(sql, params, many, context)

        def submit(web):
            try:
                with connection.execute_wrapper(synchronize_checkout):
                    if web:
                        response = web_client.post(
                            reverse("shepherd:server_history_create", args=[server.pk]),
                            {"client": project.client_id, "project": project.pk, "server": server.pk,
                             "activity_type": activity.pk, "server_role": role.pk,
                             "start_date": today, "end_date": today},
                        )
                    else:
                        response = Client().post(
                            reverse("api:graphql_checkout_server"),
                            {"input": {"projectId": project.pk, "serverId": server.pk,
                                       "activityTypeId": activity.pk, "serverRoleId": role.pk,
                                       "startDate": today, "endDate": today}},
                            content_type="application/json",
                            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                            HTTP_AUTHORIZATION=f"Bearer {token}",
                        )
                    return response.status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            web_status, api_status = executor.map(submit, (True, False))
        self.assertIn((web_status, api_status), [(302, 400), (200, 200)])
        self.assertEqual(server.serverhistory_set.count(), 1)
        server.refresh_from_db()
        self.assertEqual(server.server_status, unavailable)


class CheckoutDeleteViewTests(TestCase):
    """
    Collection of tests for ``CheckoutDeleteView`` class and related
    :view:`api.GraphqlDomainReleaseAction` and :view:`api.GraphqlServerReleaseAction`.
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.domain_uri = reverse("api:graphql_domain_checkout_delete")
        cls.server_uri = reverse("api:graphql_server_checkout_delete")

        cls.project = ProjectFactory()
        cls.other_project = ProjectFactory()
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)

        cls.domain_available = DomainStatusFactory(domain_status="Available")
        cls.domain_unavailable = DomainStatusFactory(domain_status="Unavailable")
        cls.domain = DomainFactory(domain_status=cls.domain_unavailable)
        cls.domain_checkout = HistoryFactory(domain=cls.domain, project=cls.project)

        cls.other_domain = DomainFactory(domain_status=cls.domain_unavailable)
        cls.other_checkout = HistoryFactory(
            domain=cls.other_domain, project=cls.other_project
        )

        cls.server_available = ServerStatusFactory(server_status="Available")
        cls.server_unavailable = ServerStatusFactory(server_status="Unavailable")
        cls.server = StaticServerFactory(server_status=cls.server_unavailable)
        cls.server_checkout = ServerHistoryFactory(
            server=cls.server, project=cls.project
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def generate_data(self, checkout_id):
        return {
            "input": {
                "checkoutId": checkout_id,
            }
        }

    def test_deleting_domain_checkout(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.domain_uri,
            data=self.generate_data(self.domain_checkout.pk),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.domain_available)

    def test_invalid_domain_registration_dates_return_validation_error(self):
        type(self.domain).objects.filter(pk=self.domain.pk).update(expiration=self.domain.creation - timedelta(days=1))
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.domain_uri,
            data=self.generate_data(self.domain_checkout.pk),
            content_type="application/json",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("expiration date", response.json()["message"])
        self.domain_checkout.refresh_from_db()
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.domain_unavailable)

    def test_deleting_older_server_history_preserves_current_checkout(self):
        for offset in (0, 1):
            with self.subTest(days=offset):
                server = StaticServerFactory(server_status=self.server_unavailable)
                older = ServerHistoryFactory(server=server, end_date=date.today() + timedelta(days=offset))
                ServerHistoryFactory(server=server, end_date=date.today())
                older.delete()
                server.refresh_from_db()
                self.assertEqual(server.server_status, self.server_unavailable)

    def test_deleting_server_checkout(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.server_uri,
            data=self.generate_data(self.server_checkout.pk),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.server.refresh_from_db()
        self.assertEqual(self.server.server_status, self.server_available)

    def test_deleting_domain_checkout_without_access(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.domain_uri,
            data=self.generate_data(self.other_checkout.pk),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)
        result = {
            "message": "Unauthorized access",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_deleting_invalid_checkout(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.domain_uri,
            data=self.generate_data(checkout_id=999),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "Checkout does not exist",
            "extensions": {
                "code": "HistoryDoesNotExist",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)


class GraphqlDeleteReportTemplateAction(TestCase):
    """Collection of tests for :view:`GraphqlDeleteReportTemplateAction`."""

    @classmethod
    def setUpTestData(cls):
        cls.ReportTemplate = ReportTemplateFactory._meta.model

        cls.user = UserFactory(password=PASSWORD)
        cls.template_manager = UserFactory(
            password=PASSWORD,
            enable_template_management=True,
        )
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.admin_user = UserFactory(password=PASSWORD, role="admin")
        cls.uri = reverse("api:graphql_delete_template")

        cls.template = ReportTemplateFactory()
        cls.protected_template = ReportTemplateFactory(protected=True)
        cls.client = ClientFactory()
        cls.client_template = ReportTemplateFactory(client=cls.client)

    def setUp(self):
        self.client = Client()

    def generate_data(self, template_id):
        return {
            "input": {
                "templateId": template_id,
            }
        }

    def test_manager_can_delete_template(self):
        _, token = generate_user_jwt(self.mgr_user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            self.ReportTemplate.objects.filter(id=self.template.id).exists()
        )

    def test_admin_can_delete_client_template(self):
        _, token = generate_user_jwt(self.admin_user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.client_template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            self.ReportTemplate.objects.filter(id=self.client_template.id).exists()
        )

    def test_user_cannot_delete_template(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertTrue(
            self.ReportTemplate.objects.filter(id=self.template.id).exists()
        )

    def test_template_manager_can_delete_global_protected_template(self):
        _, token = generate_user_jwt(self.template_manager)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.protected_template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            self.ReportTemplate.objects.filter(id=self.protected_template.id).exists()
        )

    def test_template_manager_cannot_delete_inaccessible_client_template(self):
        _, token = generate_user_jwt(self.template_manager)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.client_template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(
            self.ReportTemplate.objects.filter(id=self.client_template.id).exists()
        )

    def test_deleting_template_with_invalid_id(self):
        _, token = generate_user_jwt(self.mgr_user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(999),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_deleting_protected_template_with_access(self):
        _, token = generate_user_jwt(self.mgr_user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.protected_template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_deleting_protected_template_without_access(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.protected_template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)

        self.assertTrue(
            self.ReportTemplate.objects.filter(id=self.protected_template.id).exists()
        )

        response = self.client.post(
            self.uri,
            data=self.generate_data(self.client_template.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(
            self.ReportTemplate.objects.filter(id=self.client_template.id).exists()
        )


class GraphqlUploadReportTemplateViewTests(TestCase):
    """Collection of tests for :view:`GraphqlUploadReportTemplateView`."""

    @classmethod
    def setUpTestData(cls):
        cls.ReportTemplate = ReportTemplateFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)
        cls.template_manager = UserFactory(
            password=PASSWORD,
            enable_template_management=True,
        )
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.admin_user = UserFactory(password=PASSWORD, role="admin")
        cls.source_template = ReportTemplateFactory()
        cls.template_client = ClientFactory()
        ProjectAssignmentFactory(
            project=ProjectFactory(client=cls.template_client),
            operator=cls.user,
        )
        cls.uri = reverse("api:graphql_upload_report_template")

    def setUp(self):
        self.client = Client()

    def generate_data(self, protected, client=None):
        with self.source_template.document.open("rb") as template_file:
            file_base64 = base64.b64encode(template_file.read()).decode("ascii")

        return {
            "input": {
                "file_base64": file_base64,
                "filename": "uploaded-template.docx",
                "name": "Uploaded Template",
                "description": "Uploaded through the Hasura action",
                "protected": protected,
                "changelog": "",
                "landscape": False,
                "filename_override": "",
                "tags": "",
                "client": client,
                "doc_type": self.source_template.doc_type_id,
                "p_style": "Normal",
                "evidence_image_width": None,
                "evidence_image_alignment": "USE_GLOBAL",
            }
        }

    def upload(self, user, protected, client=None):
        _, token = generate_user_jwt(user)
        return self.client.post(
            self.uri,
            data=self.generate_data(protected, client),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )

    def test_user_cannot_mark_uploaded_template_as_protected(self):
        response = self.upload(
            self.user,
            protected=True,
            client=self.template_client.id,
        )

        self.assertEqual(response.status_code, 201)
        template = self.ReportTemplate.objects.get(id=response.json()["id"])
        self.assertFalse(template.protected)
        self.assertEqual(template.client, self.template_client)

    def test_user_cannot_upload_global_template(self):
        response = self.upload(self.user, protected=False)

        self.assertEqual(response.status_code, 401)
        self.assertFalse(
            self.ReportTemplate.objects.filter(
                name="Uploaded Template",
                uploaded_by=self.user,
            ).exists()
        )

    def test_manager_can_mark_uploaded_template_as_protected(self):
        response = self.upload(self.mgr_user, protected=True)

        self.assertEqual(response.status_code, 201)
        template = self.ReportTemplate.objects.get(id=response.json()["id"])
        self.assertTrue(template.protected)

    def test_template_manager_can_upload_protected_global_template(self):
        response = self.upload(self.template_manager, protected=True)

        self.assertEqual(response.status_code, 201)
        template = self.ReportTemplate.objects.get(id=response.json()["id"])
        self.assertTrue(template.protected)
        self.assertIsNone(template.client)

    def test_admin_can_mark_uploaded_template_as_protected(self):
        response = self.upload(self.admin_user, protected=True)

        self.assertEqual(response.status_code, 201)
        template = self.ReportTemplate.objects.get(id=response.json()["id"])
        self.assertTrue(template.protected)


class GraphqlAttachFindingAction(TestCase):
    """Collection of tests for :view:`GraphqlAttachFinding`."""

    @classmethod
    def setUpTestData(cls):
        cls.ReportFindingLink = ReportFindingLinkFactory._meta.model

        cls.user = UserFactory(password=PASSWORD)
        cls.other_user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("api:graphql_attach_finding")

        cls.project = ProjectFactory()
        cls.report = ReportFactory(project=cls.project)
        cls.tags = ["severity:high, att&ck:t1159"]
        cls.finding = FindingFactory(tags=cls.tags)
        _ = ProjectAssignmentFactory(project=cls.project, operator=cls.user)

    def setUp(self):
        self.client = Client()

    def generate_data(self, finding_id, report_id):
        return {
            "input": {
                "findingId": finding_id,
                "reportId": report_id,
            }
        }

    def test_attaching_finding(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.finding.id, self.report.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        new_finding = response.json()["id"]
        self.assertTrue(self.ReportFindingLink.objects.filter(id=new_finding).exists())
        self.assertEqual(len(self.finding.tags.similar_objects()), 1)
        self.assertEqual(
            len(
                self.ReportFindingLink.objects.get(
                    id=new_finding
                ).tags.similar_objects()
            ),
            len(self.finding.tags.similar_objects()),
        )
        self.assertEqual(list(self.finding.tags.names()), self.tags)

    def test_attaching_finding_with_invalid_report(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.finding.id, 999),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        data = {
            "message": "Report does not exist",
            "extensions": {"code": "ReportDoesNotExist"},
        }
        self.assertJSONEqual(force_str(response.content), data)

    def test_attaching_finding_with_invalid_finding(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(999, self.report.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        data = {
            "message": "Finding does not exist",
            "extensions": {"code": "FindingDoesNotExist"},
        }
        self.assertJSONEqual(force_str(response.content), data)

    def test_attaching_finding_with_mgr_access(self):
        _, token = generate_user_jwt(self.mgr_user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.finding.id, self.report.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_attaching_finding_without_access(self):
        _, token = generate_user_jwt(self.other_user)
        response = self.client.post(
            self.uri,
            data=self.generate_data(self.finding.id, self.report.id),
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)


class GraphqlUploadEvidenceViewTests(TestCase):
    """Collection of tests for :view:`api:GraphqlUploadEvidenceView`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.disallowed_user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_upload_evidence")
        cls.project = ProjectFactory()
        cls.assignment = ProjectAssignmentFactory(
            project=cls.project, operator=cls.user
        )
        cls.report = ReportFactory(project=cls.project)
        cls.finding = ReportFindingLinkFactory(report=cls.report)

    def setUp(self):
        self.client = Client()

    def test_upload_report(self):
        _, token = generate_user_jwt(self.user)
        data = {
            "filename": "test.txt",
            "file_base64": base64.b64encode(b"Hello, world!").decode("ascii"),
            "friendly_name": "test_evidence",
            "description": "This was added via graphql",
            "caption": "Graphql Evidence",
            "tags": "foo,bar,baz",
            "report": str(self.report.pk),
        }
        response = self.client.post(
            self.uri,
            data={"input": data},
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 201, response.content)
        id = response.json()["id"]
        evidence = Evidence.objects.get(pk=id)
        self.assertEqual(evidence.caption, data["caption"])
        self.assertEqual(evidence.document.read(), "Hello, world!".encode("utf-8"))
        self.assertEqual(evidence.pk, self.report.evidence_set.all().get().pk)

    def test_upload_report_accepts_empty_legacy_finding_values(self):
        _, token = generate_user_jwt(self.user)
        for field_name, value in (
            ("finding", None),
            ("finding", ""),
            ("findingId", None),
            ("findingId", ""),
        ):
            with self.subTest(field_name=field_name, value=value):
                data = {
                    "filename": "test.txt",
                    "file_base64": base64.b64encode(b"Hello, world!").decode("ascii"),
                    "friendly_name": f"test_evidence_{field_name}_{value!r}",
                    "description": "This was added via graphql",
                    "caption": "Graphql Evidence",
                    "tags": "foo,bar,baz",
                    "report": str(self.report.pk),
                    field_name: value,
                }
                response = self.client.post(
                    self.uri,
                    data={"input": data},
                    content_type="application/json",
                    **{
                        "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                        "HTTP_AUTHORIZATION": f"Bearer {token}",
                    },
                )
                self.assertEqual(response.status_code, 201, response.content)
                evidence = Evidence.objects.get(pk=response.json()["id"])
                self.assertEqual(evidence.report_id, self.report.pk)
                self.assertIsNone(getattr(evidence, "finding_id", None))

    def test_upload_report_forbidden(self):
        _, token = generate_user_jwt(self.disallowed_user)
        data = {
            "filename": "test.txt",
            "file_base64": base64.b64encode(b"Hello, world!").decode("ascii"),
            "friendly_name": "test_evidence",
            "description": "This was added via graphql",
            "caption": "Graphql Evidence",
            "tags": "foo,bar,baz",
            "report": str(self.report.pk),
        }
        response = self.client.post(
            self.uri,
            data={"input": data},
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertNotEqual(response.status_code, 201, response.content)

    def test_upload_report_required(self):
        _, token = generate_user_jwt(self.user)
        data = {
            "filename": "test.txt",
            "file_base64": base64.b64encode(b"Hello, world!").decode("ascii"),
            "friendly_name": "test_evidence",
            "description": "This was added via graphql",
            "caption": "Graphql Evidence",
            "tags": "foo,bar,baz",
        }
        response = self.client.post(
            self.uri,
            data={"input": data},
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401, response.content)
        self.assertEqual(response.json()["extensions"]["code"], "Invalid")
        self.assertIn("report:", response.json()["message"])
        self.assertFalse(
            Evidence.objects.filter(friendly_name=data["friendly_name"]).exists()
        )

    def test_upload_finding_rejected(self):
        _, token = generate_user_jwt(self.user)
        data = {
            "filename": "test.txt",
            "file_base64": base64.b64encode(b"Hello, world!").decode("ascii"),
            "friendly_name": "test_evidence",
            "description": "This was added via graphql",
            "caption": "Graphql Evidence",
            "tags": "foo,bar,baz",
            "finding": str(self.finding.pk),
        }
        response = self.client.post(
            self.uri,
            data={"input": data},
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401, response.content)
        self.assertFalse(
            Evidence.objects.filter(friendly_name=data["friendly_name"]).exists()
        )

    def test_upload_evidence_oversized_payload_rejected(self):
        """Regression test: payloads exceeding GHOSTWRITER_MAX_FILE_SIZE must return 413, not exhaust memory."""
        _, token = generate_user_jwt(self.user)
        # Build a body one byte over the transport envelope cap for large-input uploads
        oversized_body = b"x" * ((settings.GHOSTWRITER_MAX_FILE_SIZE * 2) + 1)
        response = self.client.post(
            self.uri,
            data=oversized_body,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["extensions"]["code"], "PayloadTooLarge")

    def test_upload_evidence_accepts_valid_file_when_encoded_body_exceeds_file_limit(
        self,
    ):
        """Base64+JSON overhead should not cause a valid sub-limit file upload to be rejected."""
        _, token = generate_user_jwt(self.user)
        file_bytes = b"x" * 90
        data = {
            "filename": "test.txt",
            "file_base64": base64.b64encode(file_bytes).decode("ascii"),
            "friendly_name": "test_evidence",
            "description": "This was added via graphql",
            "caption": "Graphql Evidence",
            "tags": "foo,bar,baz",
            "report": str(self.report.pk),
        }
        request_body = json.dumps({"input": data}).encode("utf-8")
        max_file_size = (len(file_bytes) + len(request_body)) // 2

        with override_settings(GHOSTWRITER_MAX_FILE_SIZE=max_file_size):
            self.assertGreater(len(request_body), settings.GHOSTWRITER_MAX_FILE_SIZE)
            self.assertLessEqual(len(file_bytes), settings.GHOSTWRITER_MAX_FILE_SIZE)

            response = self.client.post(
                self.uri,
                data=request_body,
                content_type="application/json",
                **{
                    "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                    "HTTP_AUTHORIZATION": f"Bearer {token}",
                },
            )
        self.assertEqual(response.status_code, 201, response.content)


class GraphqlGenerateCodenameActionTests(TestCase):
    """Collection of tests for :view:`GraphqlGenerateCodenameAction`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_generate_codename")

    def setUp(self):
        self.client = Client()

    def test_generating_codename(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)


class GraphqlGetExtraFieldSpecActionTests(TestCase):
    """Collection of tests for :view:`api:GraphqlGetExtraFieldSpecAction`."""

    fixtures = ["ghostwriter/commandcenter/fixtures/initial.json"]

    @classmethod
    def setUpTestData(cls):
        cls.ExtraFieldModel = ExtraFieldModelFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_get_extra_field_spec")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_graphql_get_extra_field_spec(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data={"input": {"model": "finding"}},
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data={"input": {"model": "Finding"}},
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data={"input": {"model": "Reporting.Finding"}},
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

        extra_field_model = self.ExtraFieldModel.objects.get(pk="reporting.Finding")
        ExtraFieldSpecFactory(
            internal_name="test_field",
            display_name="Test Field",
            type="single_line_text",
            target_model=extra_field_model,
        )

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data={"input": {"model": "finding"}},
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["extraFieldSpec"]["test_field"]["internalName"],
            "test_field",
        )

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data={"input": {"model": "bad_model_name"}},
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["message"], "Model does not exist")

    def test_graphql_get_extra_field_spec_preserves_position_order(self):
        _, token = generate_user_jwt(self.user)
        extra_field_model = self.ExtraFieldModel.objects.get(pk="reporting.Finding")
        third = ExtraFieldSpecFactory(
            internal_name="third_field",
            display_name="Third Field",
            type="single_line_text",
            target_model=extra_field_model,
            position=3,
        )
        first = ExtraFieldSpecFactory(
            internal_name="first_field",
            display_name="First Field",
            type="single_line_text",
            target_model=extra_field_model,
            position=1,
        )
        second = ExtraFieldSpecFactory(
            internal_name="second_field",
            display_name="Second Field",
            type="single_line_text",
            target_model=extra_field_model,
            position=2,
        )

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data={"input": {"model": "finding"}},
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.json()["extraFieldSpec"].keys()),
            [first.internal_name, second.internal_name, third.internal_name],
        )

    def test_graphql_get_extra_field_spec_with_project_service_token(self):
        project = ProjectFactory()
        token = create_project_read_service_token(self.user, project)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data={"input": {"model": "finding"}},
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )

        self.assertEqual(response.status_code, 200)


class HasuraCreateUserTests(TestCase):
    """Collection of tests for :view:`api:GraphqlUserCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD, role="admin")
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.unprivileged_user = UserFactory(password=PASSWORD, role="user")
        cls.uri = reverse("api:graphql_create_user")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def generate_data(self, name, email, username, role, **kwargs):
        return {
            "input": {
                "name": name,
                "email": email,
                "username": username,
                "role": role,
                "password": PASSWORD,
                **kwargs,
            }
        }

    def test_graphql_create_user(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.generate_data(
                "validuser",
                "validuser@specterops.io",
                "validuser",
                "user",
                requiremfa=True,
                timezone="America/New_York",
                enableFindingCreate=False,
                enableFindingEdit=False,
                enableFindingDelete=False,
                enableObservationCreate=False,
                enableObservationEdit=False,
                enableObservationDelete=False,
                enableTemplateManagement=True,
                phone="123-456-7890",
            ),
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 200)

        created_user = User.objects.get(username="validuser")
        self.assertEqual(created_user.email, "validuser@specterops.io")
        self.assertEqual(created_user.require_mfa, True)
        self.assertTrue(created_user.enable_template_management)

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.generate_data(
                "validuser", "validuser@specterops.io", "validuser", "user"
            ),
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "A user with that username already exists",
            "extensions": {
                "code": "UserAlreadyExists",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_create_user_with_bad_timezone(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.generate_data(
                "badtimezone",
                "badtimezone@specterops.io",
                "badtimezone",
                "user",
                timezone="PST",
            ),
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "Invalid timezone",
            "extensions": {
                "code": "InvalidTimezone",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_create_user_with_bad_role(self):
        _, token = generate_user_jwt(self.user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.generate_data(
                "badrole", "badrole@specterops.io", "badrole", "invalid"
            ),
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 400)
        result = {
            "message": "Invalid user role",
            "extensions": {
                "code": "InvalidUserRole",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_create_user_with_manager_user(self):
        _, token = generate_user_jwt(self.mgr_user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.generate_data(
                "mgruser", "mgruser@specterops.io", "mgruser", "manager"
            ),
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)
        result = {
            "message": "Unauthorized to create user with this role",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_graphql_create_user_with_unprivileged_user(self):
        _, token = generate_user_jwt(self.unprivileged_user)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.generate_data(
                "unprivileged", "unprivileged@specterops.io", "unprivileged", "manager"
            ),
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {token}",
            },
        )
        self.assertEqual(response.status_code, 401)
        result = {
            "message": "Unauthorized access",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)


class GraphqlDomainByNameTests(TestCase):
    @patch("ghostwriter.api.views.requests.post")
    def test_lookup_uses_canonical_name_and_caller_credential(self, post):
        _, token = generate_user_jwt(UserFactory(role="user"))
        post.return_value.json.return_value = {"data": {"domain": []}}
        uri = reverse("api:graphql_domain_by_name")
        for name in ("bücher.example", "XN--BCHER-KVA.EXAMPLE."):
            response = self.client.post(
                uri, {"input": {"name": name}}, content_type="application/json",
                HTTP_HASURA_ACTION_SECRET=ACTION_SECRET, HTTP_AUTHORIZATION=f"Bearer {token}",
            )
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json())
            self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": f"Bearer {token}"})
            self.assertEqual(post.call_args.kwargs["json"]["variables"], {"name": "xn--bcher-kva.example"})


class GraphqlSaveDomainTests(TestCase):
    def test_expiration_before_purchase_is_rejected_on_create_and_partial_update(self):
        _, token = generate_user_jwt(UserFactory(role="user"))
        existing = DomainFactory(creation=date(2025, 1, 1), expiration=date(2026, 1, 1))
        create_fields = {
            "name": "invalid-dates.example",
            "creation": "2025-01-01",
            "expiration": "2024-12-31",
            "domainStatusId": existing.domain_status_id,
            "healthStatusId": existing.health_status_id,
            "whoisStatusId": existing.whois_status_id,
        }
        for domain_id, fields in (
            (None, create_fields),
            (existing.pk, {"creation": "2026-01-02"}),
            (existing.pk, {"expiration": "2024-12-31"}),
        ):
            with self.subTest(fields=fields):
                response = self.client.post(
                    reverse("api:graphql_save_domain"),
                    {"input": {"domain": fields, "domainId": domain_id}},
                    content_type="application/json",
                    HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                    HTTP_AUTHORIZATION=f"Bearer {token}",
                )
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json()["message"], "The provided expiration date comes before the purchase date.")
        self.assertFalse(type(existing).objects.filter(name=create_fields["name"]).exists())
        existing.refresh_from_db()
        self.assertEqual((existing.creation, existing.expiration), (date(2025, 1, 1), date(2026, 1, 1)))

    def test_update_registrar_lock(self):
        domain = DomainFactory()
        for role, locked in (("user", True), ("manager", False)):
            with self.subTest(role=role):
                _, token = generate_user_jwt(UserFactory(role=role))
                response = self.client.post(
                    reverse("api:graphql_save_domain"),
                    {"input": {"domainId": domain.pk, "domain": {"registrarLocked": locked}}},
                    content_type="application/json",
                    HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                    HTTP_AUTHORIZATION=f"Bearer {token}",
                )
                self.assertEqual(response.status_code, 200, response.content)
                domain.refresh_from_db()
                self.assertEqual(domain.registrar_locked, locked)

    def test_checkout_blocks_inventory_changes_but_allows_other_edits(self):
        user = UserFactory(role="user")
        _, token = generate_user_jwt(user)
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        domain = DomainFactory(domain_status=unavailable)
        HistoryFactory(domain=domain, operator=user)
        uri = reverse("api:graphql_save_domain")

        def save(status_id):
            return self.client.post(
                uri,
                {"input": {"domain": {"domainStatusId": status_id, "description": "Edited"}, "domainId": domain.pk}},
                content_type="application/json",
                HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )

        for status in ("Available", "Reserved"):
            with self.subTest(status=status):
                response = save(DomainStatusFactory(domain_status=status).pk)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(
                    response.json()["message"],
                    "Wait for this domain's checkout to end or release it before trying to change inventory status.",
                )
        domain.refresh_from_db()
        self.assertEqual(domain.domain_status, unavailable)
        self.assertTrue(domain.current_checkout())

        response = save(str(unavailable.pk))
        self.assertEqual(response.status_code, 200, response.content)
        domain.refresh_from_db()
        self.assertEqual(domain.description, "Edited")
        self.assertEqual(domain.domain_status, unavailable)

    def test_rejects_null_text_fields_on_create_and_update(self):
        user = UserFactory(role="user")
        _, token = generate_user_jwt(user)
        existing = DomainFactory(name="existing.example")
        model = type(existing)
        uri = reverse("api:graphql_save_domain")
        create_fields = {
            "name": "new.example",
            "creation": "2025-01-01",
            "expiration": "2027-01-01",
            "whoisStatusId": existing.whois_status_id,
            "healthStatusId": existing.health_status_id,
            "domainStatusId": existing.domain_status_id,
        }
        for domain_id in (None, existing.pk):
            for field in ("registrar", "description", "burnedExplanation"):
                with self.subTest(domain_id=domain_id, field=field):
                    fields = create_fields if domain_id is None else {"name": "renamed.example"}
                    response = self.client.post(
                        uri,
                        {"input": {"domain": {**fields, field: None}, "domainId": domain_id}},
                        content_type="application/json",
                        HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                        HTTP_AUTHORIZATION=f"Bearer {token}",
                    )
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(response.json()["message"], f"{field} cannot be null.")

        self.assertFalse(model.objects.filter(name="new.example").exists())
        existing.refresh_from_db()
        self.assertEqual(existing.name, "existing.example")

    def test_equivalent_domain_names_share_the_canonical_key(self):
        user = UserFactory(role="user")
        _, token = generate_user_jwt(user)
        existing = DomainFactory(name="placeholder.example")
        model = type(existing)
        uri = reverse("api:graphql_save_domain")
        fields = {
            "creation": "2025-01-01",
            "expiration": "2027-01-01",
            "whoisStatusId": existing.whois_status_id,
            "healthStatusId": existing.health_status_id,
            "domainStatusId": existing.domain_status_id,
        }

        def save(name, domain_id=None):
            return self.client.post(
                uri,
                {"input": {"domain": {**fields, "name": name}, "domainId": domain_id}},
                content_type="application/json",
                HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )

        created = save("bücher.example")
        self.assertEqual(created.status_code, 200, created.content)
        self.assertEqual(created.json()["name"], "xn--bcher-kva.example")
        pk = created.json()["id"]
        self.assertEqual(save("XN--BCHER-KVA.EXAMPLE.").status_code, 400)
        self.assertEqual(save("bücher.example.", existing.pk).status_code, 400)
        self.assertEqual(save("XN--BCHER-KVA.EXAMPLE.", pk).json(), created.json())
        self.assertEqual(model.objects.get(pk=pk).name, "xn--bcher-kva.example")
        self.assertEqual(model.objects.get(pk=existing.pk).name, "placeholder.example")


# Tests related to Hasura Event Triggers


class GraphqlDomainUpdateEventTests(TestCase):
    """Collection of tests for :view:`api:GraphqlDomainUpdateEvent`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_domain_update_event")
        cls.available_status = DomainStatusFactory(domain_status="Available")
        cls.domain = DomainFactory(
            name="chrismaddalena.com",
            domain_status=cls.available_status,
            expiration=date.today() - timedelta(days=1),
            auto_renew=False,
        )
        cls.sample_data = {
            "event": {
                "data": {
                    "new": {
                        "expired": False,
                        "registrar": "Hover",
                        "description": "<p>The personal website and blog of Christopher Maddalena</p>",
                        "last_health_check": "",
                        "auto_renew": False,
                        "expiration": cls.domain.expiration.isoformat(),
                        "reset_dns": False,
                        "vt_permalink": "",
                        "burned_explanation": "",
                        "creation": "2010-03-25",
                        "domain_status_id": cls.available_status.id,
                        "last_used_by_id": "",
                        "name": "Chrismaddalena.com",
                        "categorization": "",
                        "health_status_id": cls.domain.health_status.id,
                        "id": cls.domain.id,
                        "whois_status_id": 1,
                        "dns": {},
                    },
                    "old": {},
                },
            }
        }

    def setUp(self):
        self.client = Client()
        self.sample_data = copy.deepcopy(self.sample_data)

    def test_registrar_expiration_survives_auto_renew_change(self):
        self.domain.expiration = date.today() + timedelta(days=30)
        self.domain.expired = True
        self.domain.save(update_fields=["expiration", "expired"])
        event = self.sample_data["event"]["data"]
        event["new"].update(expired=True, expiration=self.domain.expiration.isoformat())
        event["old"] = dict(event["new"], auto_renew=True)
        response = self.client.post(
            self.uri, data=self.sample_data, content_type="application/json", HTTP_HASURA_ACTION_SECRET=ACTION_SECRET
        )
        self.assertEqual(response.status_code, 200)
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.expired)

    def test_stale_registration_event_preserves_newer_expiration_flag(self):
        self.domain.expiration = date.today() + timedelta(days=30)
        self.domain.expired = True
        self.domain.save(update_fields=["expiration", "expired"])
        event = self.sample_data["event"]["data"]
        event["old"] = event["new"].copy()
        event["new"]["expiration"] = self.domain.expiration.isoformat()

        response = self.client.post(
            self.uri, data=self.sample_data, content_type="application/json", HTTP_HASURA_ACTION_SECRET=ACTION_SECRET
        )

        self.assertEqual(response.status_code, 200)
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.expired)

    def test_graphql_domain_update_event(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.name, "chrismaddalena.com")
        self.assertEqual(self.domain.domain_status, self.available_status)
        self.assertTrue(self.domain.expired)

        event = self.sample_data["event"]["data"]
        event["old"] = dict(event["new"], expired=True)
        self.domain.expiration = date.today() + timedelta(days=365)
        self.domain.save(update_fields=["expiration"])
        self.sample_data["event"]["data"]["new"].update(expiration=self.domain.expiration.isoformat(), expired=True)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.domain.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.domain.domain_status, self.available_status)
        self.assertFalse(self.domain.expired)


class GraphqlOplogEntryEventTests(TestCase):
    """
    Collection of tests for :view:`api:GraphqlOplogEntryCreateEvent`,
    :view:`api:GraphqlOplogEntryUpdateEvent`, and :view:`api:GraphqlOplogEntryDeleteEvent`.
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.create_uri = reverse("api:graphql_oplogentry_create_event")
        cls.update_uri = reverse("api:graphql_oplogentry_update_event")
        cls.delete_uri = reverse("api:graphql_oplogentry_delete_event")
        cls.oplog_entry = OplogEntryFactory()
        cls.sample_data = {
            "event": {
                "session_variables": None,
                "op": "INSERT",
                "data": {
                    "old": None,
                    "new": {
                        "end_date": "2022-08-02T16:37:49.768288+00:00",
                        "command": None,
                        "tool": None,
                        "operator_name": None,
                        "dest_ip": None,
                        "start_date": "2022-08-02T16:37:49.768257+00:00",
                        "user_context": None,
                        "output": None,
                        "id": cls.oplog_entry.id,
                        "comments": None,
                        "oplog_id_id": cls.oplog_entry.oplog_id.id,
                        "source_ip": None,
                        "description": None,
                    },
                },
                "trace_context": None,
            },
            "created_at": "2022-08-02T16:37:49.773219Z",
            "id": "162a8485-97f4-49a3-9914-82e0f18549e8",
            "delivery_info": {"max_retries": 0, "current_retry": 0},
            "trigger": {"name": "CreateOplogEntry"},
            "table": {"schema": "public", "name": "oplog_oplogentry"},
        }
        cls.sample_delete_data = {
            "event": {
                "session_variables": None,
                "op": "DELETE",
                "data": {
                    "old": {
                        "end_date": "2022-08-02T16:37:49.768288+00:00",
                        "command": None,
                        "tool": "",
                        "operator_name": None,
                        "dest_ip": None,
                        "start_date": "2022-08-02T16:37:49.768257+00:00",
                        "user_context": None,
                        "output": "",
                        "id": cls.oplog_entry.id,
                        "comments": None,
                        "oplog_id_id": cls.oplog_entry.oplog_id.id,
                        "source_ip": None,
                        "description": None,
                    },
                    "new": None,
                },
                "trace_context": None,
            },
            "created_at": "2022-08-02T16:49:10.912756Z",
            "id": "359ddc5c-1f53-44f5-889a-ef1e438632d0",
            "delivery_info": {"max_retries": 0, "current_retry": 0},
            "trigger": {"name": "DeleteOplogEntry"},
            "table": {"schema": "public", "name": "oplog_oplogentry"},
        }

    def setUp(self):
        self.client = Client()

    def test_graphql_oplogentry_create_event(self):
        response = self.client.post(
            self.create_uri,
            content_type="application/json",
            data=self.sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_graphql_oplogentry_update_event(self):
        response = self.client.post(
            self.update_uri,
            content_type="application/json",
            data=self.sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)

    def sanitize(self, *fields):
        self.client.force_login(MgrFactory())
        response = self.client.post(
            reverse("oplog:ajax_oplog_sanitize", args=[self.oplog_entry.oplog_id_id]),
            {"fields": json.dumps([{"name": field} for field in fields])},
        )
        self.assertEqual(response.json()["result"], "success")

    def deliver_event(self, uri):
        response = self.client.post(uri, content_type="application/json", data=self.sample_data,
                                    HTTP_HASURA_ACTION_SECRET=ACTION_SECRET)
        self.assertEqual(response.status_code, 200)
        self.oplog_entry.refresh_from_db()

    def test_delayed_callbacks_clean_persisted_and_published_rich_text(self):
        row = type(self.oplog_entry).objects.filter(pk=self.oplog_entry.pk)
        for uri in (self.create_uri, self.update_uri):
            with self.subTest(uri=uri):
                dirty = '<p onclick="unsafe()">Keep this paragraph</p>'
                row.update(description=dirty, comments=dirty)
                self.sanitize("start_date")
                with patch("ghostwriter.oplog.signals.get_channel_layer") as layer:
                    send = layer.return_value.group_send = AsyncMock()
                    self.deliver_event(uri)
                published = json.loads(send.await_args.args[1]["text"])["data"]
                for field in ("description", "comments"):
                    self.assertEqual(getattr(self.oplog_entry, field), "<p>Keep this paragraph</p>")
                    self.assertEqual(published[field], getattr(self.oplog_entry, field))
                self.assertIsNone(self.oplog_entry.start_date)

    def test_command_only_sanitization_keeps_missing_date_defaults(self):
        type(self.oplog_entry).objects.filter(pk=self.oplog_entry.pk).update(start_date=None, end_date=None)
        self.sanitize("command")
        self.deliver_event(self.create_uri)
        self.assertIsNotNone(self.oplog_entry.start_date)
        self.assertIsNotNone(self.oplog_entry.end_date)

    def test_later_edits_preserve_only_dates_cleared_on_this_entry(self):
        row = type(self.oplog_entry).objects.filter(pk=self.oplog_entry.pk)
        row.update(end_date=None)
        self.sanitize("start_date")
        row.update(command="later Hasura edit")
        self.deliver_event(self.update_uri)
        self.assertIsNone(self.oplog_entry.start_date)
        self.assertIsNotNone(self.oplog_entry.end_date)
        self.sanitize("end_date")
        self.oplog_entry.refresh_from_db()
        self.oplog_entry.command = "later Django edit"
        self.oplog_entry.save()
        self.oplog_entry.refresh_from_db()
        self.assertIsNone(self.oplog_entry.start_date)
        self.assertIsNone(self.oplog_entry.end_date)

        # Two writes can arrive before either webhook. Restoring a date ends its
        # cleared status even if a later write makes it missing again.
        row.update(start_date=timezone.now())
        row.update(start_date=None)
        self.deliver_event(self.update_uri)
        self.assertIsNotNone(self.oplog_entry.start_date)
        self.assertIsNone(self.oplog_entry.end_date)

    def test_database_delete_removes_private_date_state(self):
        from ghostwriter.oplog.models import OplogEntryClearedDate

        self.sanitize("start_date")
        state = OplogEntryClearedDate.objects.filter(entry_id=self.oplog_entry.pk)
        self.assertTrue(state.exists())
        # Hasura deletes do not invoke Django's related-object collector.
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM oplog_oplogentry WHERE id = %s", [self.oplog_entry.pk])
        self.assertFalse(state.exists())

    def test_graphql_oplogentry_delete_event(self):
        response = self.client.post(
            self.delete_uri,
            content_type="application/json",
            data=self.sample_delete_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)


class GraphqlReportFindingEventTests(TestCase):
    """
    Collection of tests for :view:`api:GraphqlReportFindingChangeEvent` and
    :view:`api:GraphqlReportFindingDeleteEvent`.
    """

    @classmethod
    def setUpTestData(cls):
        cls.ReportFindingLink = ReportFindingLinkFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)

        cls.critical_severity = SeverityFactory(severity="Critical", weight=0)
        cls.high_severity = SeverityFactory(severity="High", weight=1)

        cls.report = ReportFactory()

        cls.change_uri = reverse("api:graphql_reportfinding_change_event")
        cls.delete_uri = reverse("api:graphql_reportfinding_delete_event")

    def setUp(self):
        self.client = Client()

    def post_change_event(self, operation, old, new):
        """Deliver a report finding Hasura event to its webhook."""
        return self.client.post(
            self.change_uri,
            content_type="application/json",
            data={
                "event": {
                    "op": operation,
                    "data": {
                        "old": old,
                        "new": new,
                    },
                },
            },
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

    def assert_contiguous_positions(self, severity):
        """Assert positions are unique and contiguous for a severity group."""
        positions = list(
            self.ReportFindingLink.objects.filter(
                report=self.report,
                severity=severity,
            )
            .order_by("position", "id")
            .values_list("position", flat=True)
        )
        self.assertEqual(positions, list(range(1, len(positions) + 1)))

    def test_model_cleaning_position(self):
        self.ReportFindingLink.objects.all().delete()
        first_finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=1
        )
        second_finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=2
        )
        third_finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=3
        )

        # Simulate an event changing the position of the first finding to `3`
        first_finding.position = 3
        first_finding.save()
        sample_data = {
            "event": {
                "op": "UPDATE",
                "data": {
                    "old": {
                        "id": first_finding.id,
                        "position": 1,
                        "severity_id": first_finding.severity.id,
                    },
                    "new": {
                        "id": first_finding.id,
                        "position": 3,
                        "severity_id": first_finding.severity.id,
                    },
                },
            },
        }

        # Submit the POST request to the event webhook
        response = self.client.post(
            self.change_uri,
            content_type="application/json",
            data=sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        first_finding.refresh_from_db()
        self.assertEqual(first_finding.position, 3)
        second_finding.refresh_from_db()
        self.assertEqual(second_finding.position, 1)
        third_finding.refresh_from_db()
        self.assertEqual(third_finding.position, 2)

        # Repeat for an `UPDATE` event with a severity change
        second_finding.severity = self.high_severity
        second_finding.save()
        sample_data = {
            "event": {
                "op": "UPDATE",
                "data": {
                    "old": {
                        "id": second_finding.id,
                        "position": second_finding.position,
                        "severity_id": self.critical_severity.id,
                    },
                    "new": {
                        "id": second_finding.id,
                        "position": second_finding.position,
                        "severity_id": self.high_severity.id,
                    },
                },
            },
        }

        response = self.client.post(
            self.change_uri,
            content_type="application/json",
            data=sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        first_finding.refresh_from_db()
        second_finding.refresh_from_db()
        third_finding.refresh_from_db()
        self.assertEqual(second_finding.position, 1)
        self.assertEqual(first_finding.position, 2)
        self.assertEqual(third_finding.position, 1)

        # Repeat for an `INSERT` event
        new_finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity
        )
        sample_data = {
            "event": {
                "op": "INSERT",
                "data": {
                    "old": None,
                    "new": {
                        "id": new_finding.id,
                        "position": 1,
                        "severity_id": new_finding.severity.id,
                    },
                },
            },
        }

        response = self.client.post(
            self.change_uri,
            content_type="application/json",
            data=sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        new_finding.refresh_from_db()
        self.assertEqual(new_finding.position, 3)

    def test_position_set_to_zero(self):
        self.ReportFindingLink.objects.all().delete()
        finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=0
        )

        # Simulate an event changing the position of the first finding to `0`
        sample_data = {
            "event": {
                "op": "INSERT",
                "data": {
                    "old": None,
                    "new": {
                        "id": finding.id,
                        "position": 0,
                        "severity_id": finding.severity.id,
                    },
                },
            },
        }

        # Submit the POST request to the event webhook
        response = self.client.post(
            self.change_uri,
            content_type="application/json",
            data=sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        finding.refresh_from_db()
        self.assertEqual(finding.position, 1)

    def test_position_set_higher_than_count(self):
        self.ReportFindingLink.objects.all().delete()
        finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=100
        )

        # Simulate an event changing the position of the first finding to `100`
        sample_data = {
            "event": {
                "op": "INSERT",
                "data": {
                    "old": None,
                    "new": {
                        "id": finding.id,
                        "position": 100,
                        "severity_id": finding.severity.id,
                    },
                },
            },
        }

        # Submit the POST request to the event webhook
        response = self.client.post(
            self.change_uri,
            content_type="application/json",
            data=sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        finding.refresh_from_db()
        total_findings = self.ReportFindingLink.objects.filter(
            report=self.report
        ).count()
        self.assertEqual(finding.position, total_findings)

    def test_position_change_on_delete(self):
        self.ReportFindingLink.objects.all().delete()

        first_finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=1
        )
        second_finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=2
        )
        third_finding = ReportFindingLinkFactory(
            report=self.report, severity=self.critical_severity, position=3
        )

        # Simulate an event deleting the second finding
        second_finding.delete()
        sample_data = {
            "event": {
                "op": "DELETE",
                "data": {
                    "old": {
                        "id": second_finding.id,
                        "position": 2,
                        "severity_id": second_finding.severity.id,
                        "report_id": second_finding.report.id,
                    },
                    "new": None,
                },
            },
        }

        # Submit the POST request to the event webhook
        response = self.client.post(
            self.delete_uri,
            content_type="application/json",
            data=sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        first_finding.refresh_from_db()
        third_finding.refresh_from_db()
        self.assertEqual(first_finding.position, 1)
        self.assertEqual(third_finding.position, 2)

    def test_bulk_insert_events_converge_without_follow_up_writes(self):
        """Bulk GraphQL inserts must not produce a self-sustaining event storm."""
        self.ReportFindingLink.objects.all().delete()
        findings = [
            ReportFindingLinkFactory(
                report=self.report,
                severity=self.critical_severity,
                position=1,
            )
            for _ in range(12)
        ]

        # Hasura delivers one insert event per row; delivery order is not a
        # meaningful ordering contract, so deliberately reverse it here.
        with CaptureQueriesContext(connection) as insert_queries:
            for finding in reversed(findings):
                response = self.post_change_event(
                    "INSERT",
                    None,
                    {
                        "id": finding.id,
                        "position": 1,
                        "severity_id": finding.severity_id,
                    },
                )
                self.assertEqual(response.status_code, 200)

        insert_updates = [
            query
            for query in insert_queries.captured_queries
            if 'UPDATE "reporting_reportfindinglink"' in query["sql"]
        ]
        self.assertEqual(len(insert_updates), 1)

        self.assert_contiguous_positions(self.critical_severity)
        positions_before_follow_up = list(
            self.ReportFindingLink.objects.filter(report=self.report)
            .order_by("id")
            .values_list("id", "position")
        )

        # Every changed position emits an update event. Once normalized, each
        # follow-up must be a no-op and, critically, must not enqueue another.
        with CaptureQueriesContext(connection) as queries:
            for finding in findings:
                finding.refresh_from_db()
                response = self.post_change_event(
                    "UPDATE",
                    {
                        "id": finding.id,
                        "position": 1,
                        "severity_id": finding.severity_id,
                    },
                    {
                        "id": finding.id,
                        "position": finding.position,
                        "severity_id": finding.severity_id,
                    },
                )
                self.assertEqual(response.status_code, 200)

        finding_updates = [
            query
            for query in queries.captured_queries
            if 'UPDATE "reporting_reportfindinglink"' in query["sql"]
        ]
        self.assertEqual(finding_updates, [])
        self.assertEqual(
            list(
                self.ReportFindingLink.objects.filter(report=self.report)
                .order_by("id")
                .values_list("id", "position")
            ),
            positions_before_follow_up,
        )

    def test_non_ordering_update_event_does_not_touch_database(self):
        """Content-only updates must not enter the ordering transaction."""
        finding = ReportFindingLinkFactory(
            report=self.report,
            severity=self.critical_severity,
            position=1,
        )
        event_data = {
            "id": finding.id,
            "position": finding.position,
            "severity_id": finding.severity_id,
        }

        with CaptureQueriesContext(connection) as queries:
            response = self.post_change_event(
                "UPDATE",
                event_data,
                event_data,
            )

        self.assertEqual(response.status_code, 200)
        finding_queries = [
            query
            for query in queries.captured_queries
            if "reporting_reportfindinglink" in query["sql"]
        ]
        self.assertEqual(finding_queries, [])

    def test_stale_position_event_preserves_newer_order(self):
        """Out-of-order Hasura events must not replay an older move."""
        self.ReportFindingLink.objects.all().delete()
        first_finding = ReportFindingLinkFactory(
            report=self.report,
            severity=self.critical_severity,
            position=1,
        )
        second_finding = ReportFindingLinkFactory(
            report=self.report,
            severity=self.critical_severity,
            position=2,
        )
        third_finding = ReportFindingLinkFactory(
            report=self.report,
            severity=self.critical_severity,
            position=3,
        )

        first_finding.position = 3
        first_finding.save()
        older_event = {
            "id": first_finding.id,
            "position": 3,
            "severity_id": first_finding.severity_id,
        }
        first_finding.position = 2
        first_finding.save()
        newer_event = {
            "id": first_finding.id,
            "position": 2,
            "severity_id": first_finding.severity_id,
        }

        response = self.post_change_event(
            "UPDATE",
            older_event,
            newer_event,
        )
        self.assertEqual(response.status_code, 200)

        response = self.post_change_event(
            "UPDATE",
            {
                "id": first_finding.id,
                "position": 1,
                "severity_id": first_finding.severity_id,
            },
            older_event,
        )
        self.assertEqual(response.status_code, 200)

        first_finding.refresh_from_db()
        second_finding.refresh_from_db()
        third_finding.refresh_from_db()
        self.assertEqual(first_finding.position, 2)
        self.assertEqual(second_finding.position, 1)
        self.assertEqual(third_finding.position, 3)
        self.assert_contiguous_positions(self.critical_severity)


class GraphqlReportFindingConcurrentEventTests(TransactionTestCase):
    """Concurrency regression coverage for report finding Hasura events."""

    def setUp(self):
        self.ReportFindingLink = ReportFindingLinkFactory._meta.model
        self.critical_severity = SeverityFactory(severity="Critical", weight=0)
        self.report = ReportFactory()
        self.change_uri = reverse("api:graphql_reportfinding_change_event")

    def test_concurrent_bulk_insert_events_converge(self):
        """Concurrent insert events must serialize and leave one stable order."""
        findings = [
            ReportFindingLinkFactory(
                report=self.report,
                severity=self.critical_severity,
                position=1,
            )
            for _ in range(8)
        ]
        start = Barrier(len(findings))

        def deliver_event(finding):
            close_old_connections()
            try:
                start.wait()
                response = Client().post(
                    self.change_uri,
                    content_type="application/json",
                    data={
                        "event": {
                            "op": "INSERT",
                            "data": {
                                "old": None,
                                "new": {
                                    "id": finding.id,
                                    "position": 1,
                                    "severity_id": finding.severity_id,
                                },
                            },
                        },
                    },
                    **{
                        "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                    },
                )
                return response.status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=len(findings)) as executor:
            statuses = list(executor.map(deliver_event, findings))

        self.assertEqual(statuses, [200] * len(findings))
        positions = list(
            self.ReportFindingLink.objects.filter(
                report=self.report,
                severity=self.critical_severity,
            )
            .order_by("position", "id")
            .values_list("position", flat=True)
        )
        self.assertEqual(positions, list(range(1, len(findings) + 1)))


class GraphqlProjectContactUpdateEventTests(TestCase):
    """Collection of tests for :view:`api:GraphqlProjectContactUpdateEvent`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_projectcontact_update_event")

        cls.project = ProjectFactory()
        cls.primary_contact = ProjectContactFactory(primary=True, project=cls.project)
        cls.other_contact = ProjectContactFactory(primary=False, project=cls.project)
        cls.sample_data = {
            "event": {
                "data": {
                    "new": {
                        "id": cls.other_contact.id,
                        "name": cls.other_contact.name,
                        "job_title": cls.other_contact.job_title,
                        "email": cls.other_contact.email,
                        "phone": cls.other_contact.phone,
                        "description": cls.other_contact.description,
                        "timezone": cls.other_contact.timezone.key,
                        "project": cls.project.id,
                        "primary": True,
                    },
                    "old": {
                        "id": cls.other_contact.id,
                        "name": cls.other_contact.name,
                        "job_title": cls.other_contact.job_title,
                        "email": cls.other_contact.email,
                        "phone": cls.other_contact.phone,
                        "description": cls.other_contact.description,
                        "timezone": cls.other_contact.timezone.key,
                        "project": cls.project.id,
                        "primary": cls.other_contact.primary,
                    },
                },
            }
        }

    def setUp(self):
        self.client = Client()

    def test_graphql_projectcontact_update_event(self):
        self.assertTrue(self.primary_contact.primary)
        self.assertFalse(self.other_contact.primary)

        self.other_contact.primary = True
        self.other_contact.save()

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.sample_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)

        self.primary_contact.refresh_from_db()
        self.assertFalse(self.primary_contact.primary)
        self.other_contact.refresh_from_db()
        self.assertTrue(self.other_contact.primary)


class GraphqlProjectObjectiveUpdateEventTests(TestCase):
    """Collection of tests for :view:`api:GraphqlProjectObjectiveUpdateEvent`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_projectobjective_update_event")

        cls.project = ProjectFactory()
        cls.objective = ProjectObjectiveFactory(project=cls.project, complete=False)
        cls.complete_data = {
            "event": {
                "data": {
                    "new": {
                        "id": cls.objective.id,
                        "complete": False,
                        "deadline": cls.objective.deadline,
                    },
                    "old": {
                        "id": cls.objective.id,
                        "complete": True,
                        "deadline": cls.objective.deadline,
                    },
                },
            }
        }
        cls.incomplete_data = {
            "event": {
                "data": {
                    "new": {
                        "id": cls.objective.id,
                        "complete": True,
                        "deadline": cls.objective.deadline,
                    },
                    "old": {
                        "id": cls.objective.id,
                        "complete": False,
                        "deadline": cls.objective.deadline,
                    },
                },
            }
        }

    def setUp(self):
        self.client = Client()

    def test_graphql_projectobjective_update_event(self):
        self.objective.complete = True
        self.objective.save()

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.complete_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)

        self.objective.refresh_from_db()
        self.assertTrue(self.objective.complete)
        self.assertEqual(self.objective.marked_complete, date.today())

        self.objective.complete = False
        self.objective.save()

        subtask = ProjectSubtaskFactory(
            complete=False,
            parent=self.objective,
            deadline=self.objective.deadline + timedelta(days=1),
        )
        self.assertEqual(subtask.deadline, self.objective.deadline + timedelta(days=1))

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.incomplete_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)

        self.objective.refresh_from_db()
        self.assertFalse(self.objective.complete)
        self.assertFalse(self.objective.marked_complete)

        subtask.refresh_from_db()
        self.assertEqual(subtask.deadline, self.objective.deadline)


class GraphqlProjectSubTaskUpdateEventTests(TestCase):
    """Collection of tests for :view:`api:GraphqlProjectSubTaskUpdateEvent`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_projectsubtaske_update_event")

        cls.task = ProjectSubtaskFactory(complete=False)
        cls.complete_data = {
            "event": {
                "data": {
                    "new": {
                        "id": cls.task.id,
                        "complete": False,
                        "deadline": cls.task.deadline,
                    },
                    "old": {
                        "id": cls.task.id,
                        "complete": True,
                        "deadline": cls.task.deadline,
                    },
                },
            }
        }
        cls.incomplete_data = {
            "event": {
                "data": {
                    "new": {
                        "id": cls.task.id,
                        "complete": True,
                        "deadline": cls.task.deadline,
                    },
                    "old": {
                        "id": cls.task.id,
                        "complete": False,
                        "deadline": cls.task.deadline,
                    },
                },
            }
        }

    def setUp(self):
        self.client = Client()

    def test_graphql_projectsubtask_update_event(self):
        self.task.complete = True
        self.task.deadline = self.task.parent.deadline + timedelta(days=1)
        self.task.save()

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.complete_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)

        self.task.refresh_from_db()
        self.assertTrue(self.task.complete)
        self.assertEqual(self.task.marked_complete, date.today())
        self.assertEqual(self.task.deadline, self.task.parent.deadline)

        self.task.complete = False
        self.task.save()

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.incomplete_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)

        self.task.refresh_from_db()
        self.assertFalse(self.task.complete)
        self.assertFalse(self.task.marked_complete)


class GraphqlEvidenceUpdateEventTests(TestCase):
    """Collection of tests for :view:`api:GraphqlEvidenceUpdateEvent`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:graphql_evidence_update_event")

        cls.finding = ReportFindingLinkFactory(
            description="<p>Here is some evidence:</p><p>{{.Test Report Evidence}}</p><p>{{.ref Test Report Evidence}}</p>",
            impact="<p>Here is some evidence:</p><p>{{.Test Report Evidence}}</p><p>{{.ref Test Report Evidence}}</p>",
            mitigation="<p>Here is some evidence:</p><p>{{.Deleted Evidence}}</p><p>{{.ref Deleted Evidence}}</p>",
        )
        cls.report_evidence = EvidenceFactory(
            friendly_name="Test Report Evidence",
            report=cls.finding.report,
            document=factory.django.FileField(
                filename="finding_evidence.txt", data=b"lorem ipsum"
            ),
        )
        cls.deleted_evidence = EvidenceFactory(
            report=cls.finding.report, friendly_name="Deleted Evidence"
        )

        # Add a blank finding to the report for regression testing updates on findings with blank fields
        BlankReportFindingLinkFactory(report=cls.report_evidence.report)
        EvidenceFactory(report=cls.report_evidence.report, friendly_name="Blank Test")

        # Sample data for an update that changes the friendly name and document on report evidence
        cls.update_data_report = {
            "event": {
                "op": "UPDATE",
                "data": {
                    "new": {
                        "id": cls.report_evidence.id,
                        "document": str(cls.report_evidence.document),
                        "friendly_name": "New Name",
                        "report_id": cls.report_evidence.report.id,
                    },
                    "old": {
                        "id": cls.report_evidence.id,
                        "document": str(cls.report_evidence.document),
                        "friendly_name": cls.report_evidence.friendly_name,
                        "report_id": cls.report_evidence.report.id,
                    },
                },
            }
        }
        # Sample data for a delete event
        cls.delete_data = {
            "event": {
                "op": "DELETE",
                "data": {
                    "new": {},
                    "old": {
                        "id": cls.deleted_evidence.id,
                        "document": str(cls.deleted_evidence.document),
                        "friendly_name": cls.deleted_evidence.friendly_name,
                        "report_id": cls.deleted_evidence.report.id,
                    },
                },
            }
        }

    def setUp(self):
        self.client = Client()

    def test_graphql_evidence_update_event(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.update_data_report,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.finding.refresh_from_db()
        encoded_name = jinja_string_literal("New Name")
        inline_evidence = "{{ mk_evidence(" + encoded_name + ") }}"
        evidence_reference = "{{ mk_ref(" + encoded_name + ") }}"
        self.assertEqual(
            self.finding.description,
            f"<p>Here is some evidence:</p><p>{inline_evidence}</p>"
            f"<p>{evidence_reference}</p>",
        )
        self.assertEqual(
            self.finding.impact,
            f"<p>Here is some evidence:</p><p>{inline_evidence}</p>"
            f"<p>{evidence_reference}</p>",
        )

    def test_graphql_evidence_update_encodes_friendly_name_as_literal_data(self):
        payload = "safe}}CLIENT={{ client.name }}{{.ref safe"
        update_data = copy.deepcopy(self.update_data_report)
        update_data["event"]["data"]["new"]["friendly_name"] = payload

        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=update_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.finding.refresh_from_db()
        self.assertNotIn(payload, self.finding.description)

        captured_names = []

        def capture_name(name):
            captured_names.append(name)
            return ""

        env = prepare_jinja2_env()
        env.globals["mk_evidence"] = capture_name
        env.globals["mk_ref"] = capture_name
        rendered = env.from_string(self.finding.description).render(
            client={"name": "Victim Client"},
        )

        self.assertEqual(captured_names, [payload, payload])
        self.assertNotIn("Victim Client", rendered)

    def test_graphql_evidence_update_rewrites_an_encoded_previous_name(self):
        first_response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.update_data_report,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )
        self.assertEqual(first_response.status_code, 200)

        second_update = copy.deepcopy(self.update_data_report)
        second_update["event"]["data"]["old"]["friendly_name"] = "New Name"
        second_update["event"]["data"]["new"]["friendly_name"] = "Final Name"
        second_response = self.client.post(
            self.uri,
            content_type="application/json",
            data=second_update,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(second_response.status_code, 200)
        self.finding.refresh_from_db()
        final_literal = jinja_string_literal("Final Name")
        self.assertIn(
            "{{ mk_evidence(" + final_literal + ") }}",
            self.finding.description,
        )
        self.assertIn(
            "{{ mk_ref(" + final_literal + ") }}",
            self.finding.description,
        )
        self.assertNotIn(jinja_string_literal("New Name"), self.finding.description)

    def test_graphql_evidence_delete_event(self):
        self.assertTrue(os.path.exists(self.deleted_evidence.document.path))
        Evidence.objects.filter(pk=self.deleted_evidence.pk).delete()
        response = self.client.post(
            self.uri,
            content_type="application/json",
            data=self.delete_data,
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.exists(self.deleted_evidence.document.path))
        self.finding.refresh_from_db()
        self.assertEqual(
            self.finding.mitigation, "<p>Here is some evidence:</p><p></p>"
        )

    def test_evidence_cleanup_skips_invalid_paths_and_files_still_in_use(self):
        other_evidence = EvidenceFactory()
        current_name = self.deleted_evidence.document.name
        Evidence.objects.filter(pk=self.deleted_evidence.pk).delete()
        EvidenceFactory(report=self.finding.report, document=current_name)
        Evidence.objects.filter(pk=other_evidence.pk).delete()
        for name, path in (
            (other_evidence.document.name, other_evidence.document.path),
            (self.report_evidence.document.path, self.report_evidence.document.path),
            (current_name, self.deleted_evidence.document.path),
        ):
            with self.subTest(name=name):
                self.assertTrue(os.path.isfile(path))
                delete_data = copy.deepcopy(self.delete_data)
                delete_data["event"]["data"]["old"]["document"] = name
                response = self.client.post(
                    self.uri,
                    content_type="application/json",
                    data=delete_data,
                    HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(os.path.isfile(path))


# Tests related to CBVs for :model:`api:APIKey`


class ApiKeyRevokeTests(TestCase):
    """Collection of tests for :view:`api:ApiKeyRevoke`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.other_user = UserFactory(password=PASSWORD)
        cls.token_obj, cls.token = APIKey.objects.create_token(
            user=cls.user, name="User's Token"
        )
        cls.other_token_obj, cls.other_token = APIKey.objects.create_token(
            user=cls.other_user, name="Other User's Token"
        )
        cls.uri = reverse("api:ajax_revoke_token", kwargs={"pk": cls.token_obj.pk})
        cls.other_uri = reverse(
            "api:ajax_revoke_token", kwargs={"pk": cls.other_token_obj.pk}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_view_uri_exists_at_desired_location(self):
        data = {"result": "success", "message": "Token successfully revoked!"}
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(force_str(response.content), data)

        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.revoked, True)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_revoking_another_users_token(self):
        response = self.client_auth.post(self.other_uri)
        self.assertEqual(response.status_code, 302)


class ApiKeyExpiryUpdateTests(TestCase):
    """Collection of tests for :view:`api:ApiKeyExpiryUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.other_user = UserFactory(password=PASSWORD)
        cls.expired_at = timezone.now() - timedelta(days=1)
        cls.token_obj, cls.token = APIKey.objects.create_token(
            user=cls.user, name="User's Token", expiry_date=cls.expired_at
        )
        cls.other_token_obj, cls.other_token = APIKey.objects.create_token(
            user=cls.other_user, name="Other User's Token", expiry_date=cls.expired_at
        )
        cls.revoked_token_obj, cls.revoked_token = APIKey.objects.create_token(
            user=cls.user,
            name="Revoked Token",
            expiry_date=cls.expired_at,
            revoked=True,
        )
        cls.uri = reverse("api:update_token_expiry", kwargs={"pk": cls.token_obj.pk})
        cls.other_uri = reverse(
            "api:update_token_expiry", kwargs={"pk": cls.other_token_obj.pk}
        )
        cls.revoked_uri = reverse(
            "api:update_token_expiry", kwargs={"pk": cls.revoked_token_obj.pk}
        )
        cls.redirect_uri = reverse(
            "users:user_detail", kwargs={"username": cls.user.username}
        )

    def setUp(self):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = False
        config.save(update_fields=["token_extend_requires_rotation"])
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_expired_token_future_expiry_extends_without_rotation_by_default(self):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )
        old_token = self.token
        old_prefix = self.token_obj.token_prefix
        old_identifier = self.token_obj.identifier
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        self.token_obj.refresh_from_db()
        self.assertEqual(
            timezone.localtime(self.token_obj.expiry_date).strftime(
                "%Y-%m-%dT%H:%M:%S"
            ),
            future_expiry.strftime("%Y-%m-%dT%H:%M:%S"),
        )
        self.assertEqual(self.token_obj.identifier, old_identifier)
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertTrue(APIKey.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "api-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_shortens_active_token_without_rotation(self):
        current_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = APIKey.objects.create_token(
            user=self.user,
            name="Active Token",
            expiry_date=current_expiry,
        )
        token_obj.last_used_at = timezone.now() - timedelta(days=1)
        token_obj.save(update_fields=["last_used_at"])
        old_identifier = token_obj.identifier
        old_prefix = token_obj.token_prefix
        shorter_expiry = timezone.localtime(timezone.now() + timedelta(days=3)).replace(
            microsecond=0
        )
        response = self.client_auth.post(
            reverse("api:update_token_expiry", kwargs={"pk": token_obj.pk}),
            data={"expiry_date": shorter_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        token_obj.refresh_from_db()
        self.assertEqual(token_obj.identifier, old_identifier)
        self.assertEqual(token_obj.token_prefix, old_prefix)
        self.assertIsNotNone(token_obj.last_used_at)
        self.assertTrue(APIKey.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "api-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_extends_active_token_without_rotation_by_default(self):
        current_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = APIKey.objects.create_token(
            user=self.user,
            name="Active Token",
            expiry_date=current_expiry,
        )
        old_identifier = token_obj.identifier
        old_prefix = token_obj.token_prefix
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )

        response = self.client_auth.post(
            reverse("api:update_token_expiry", kwargs={"pk": token_obj.pk}),
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )
        auth_response = self.client.post(
            reverse("api:graphql_test"),
            data={
                "input": {
                    "id": 1,
                    "function": "test_func",
                    "args": {},
                }
            },
            content_type="application/json",
            **{
                "HTTP_HASURA_ACTION_SECRET": f"{ACTION_SECRET}",
                "HTTP_AUTHORIZATION": f"Bearer {old_token}",
            },
        )
        token_obj.refresh_from_db()

        self.assertRedirects(response, self.redirect_uri)
        self.assertEqual(token_obj.identifier, old_identifier)
        self.assertEqual(token_obj.token_prefix, old_prefix)
        self.assertEqual(auth_response.status_code, 200)

    def test_extending_active_token_rotates_when_required_by_settings(self):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = True
        config.save(update_fields=["token_extend_requires_rotation"])
        current_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = APIKey.objects.create_token(
            user=self.user,
            name="Active Token",
            expiry_date=current_expiry,
        )
        old_identifier = token_obj.identifier
        old_prefix = token_obj.token_prefix
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )

        response = self.client_auth.post(
            reverse("api:update_token_expiry", kwargs={"pk": token_obj.pk}),
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        token_obj.refresh_from_db()
        self.assertNotEqual(token_obj.identifier, old_identifier)
        self.assertNotEqual(token_obj.token_prefix, old_prefix)
        self.assertFalse(APIKey.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "api-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 1)
        self.assertTrue(APIKey.objects.is_valid(str(replacement_messages[0])))

    def test_expired_token_future_expiry_rotates_when_required_by_settings(self):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = True
        config.save(update_fields=["token_extend_requires_rotation"])
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )
        old_token = self.token
        old_prefix = self.token_obj.token_prefix
        old_identifier = self.token_obj.identifier
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        self.token_obj.refresh_from_db()
        self.assertEqual(
            timezone.localtime(self.token_obj.expiry_date).strftime(
                "%Y-%m-%dT%H:%M:%S"
            ),
            future_expiry.strftime("%Y-%m-%dT%H:%M:%S"),
        )
        self.assertNotEqual(self.token_obj.identifier, old_identifier)
        self.assertNotEqual(self.token_obj.token_prefix, old_prefix)
        self.assertFalse(APIKey.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "api-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 1)
        self.assertTrue(APIKey.objects.is_valid(str(replacement_messages[0])))

    def test_regenerate_active_token_rejects_previous_token_for_authentication(self):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = APIKey.objects.create_token(
            user=self.user,
            name="Active Token",
            expiry_date=future_expiry,
        )
        old_identifier = token_obj.identifier
        old_prefix = token_obj.token_prefix

        response = self.client_auth.post(
            reverse("api:regenerate_token", kwargs={"pk": token_obj.pk}),
        )

        self.assertRedirects(response, self.redirect_uri)
        token_obj.refresh_from_db()
        self.assertNotEqual(token_obj.identifier, old_identifier)
        self.assertNotEqual(token_obj.token_prefix, old_prefix)
        self.assertEqual(token_obj.expiry_date, future_expiry)
        self.assertFalse(APIKey.objects.is_valid(old_token))

    def test_ajax_regenerate_active_token_returns_replacement_token_without_redirect(
        self,
    ):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = APIKey.objects.create_token(
            user=self.user,
            name="Active Token",
            expiry_date=future_expiry,
        )
        old_identifier = token_obj.identifier
        old_prefix = token_obj.token_prefix

        response = self.client_auth.post(
            reverse("api:regenerate_token", kwargs={"pk": token_obj.pk}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["result"], "success")
        self.assertEqual(
            response.json()["message"],
            "API token regenerated. Please record your new token value.",
        )
        self.assertTrue(APIKey.objects.is_valid(response.json()["replacementToken"]))
        token_obj.refresh_from_db()
        self.assertNotEqual(token_obj.identifier, old_identifier)
        self.assertNotEqual(token_obj.token_prefix, old_prefix)
        self.assertEqual(token_obj.expiry_date, future_expiry)
        self.assertFalse(APIKey.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "api-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_regenerate_expired_token_is_rejected(self):
        old_identifier = self.token_obj.identifier
        old_prefix = self.token_obj.token_prefix
        old_secret_hash = self.token_obj.secret_hash
        response = self.client_auth.post(
            reverse("api:regenerate_token", kwargs={"pk": self.token_obj.pk}),
        )

        self.assertRedirects(response, self.redirect_uri)
        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.identifier, old_identifier)
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertEqual(self.token_obj.secret_hash, old_secret_hash)
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "api-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_ajax_regenerate_expired_token_is_rejected_without_redirect(self):
        old_identifier = self.token_obj.identifier
        old_prefix = self.token_obj.token_prefix
        old_secret_hash = self.token_obj.secret_hash
        response = self.client_auth.post(
            reverse("api:regenerate_token", kwargs={"pk": self.token_obj.pk}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["result"], "error")
        self.assertEqual(
            response.json()["message"],
            "Expired tokens must have expiry extended before regeneration.",
        )
        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.identifier, old_identifier)
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertEqual(self.token_obj.secret_hash, old_secret_hash)

    def test_rejects_past_expiry(self):
        old_prefix = self.token_obj.token_prefix
        old_secret_hash = self.token_obj.secret_hash
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": self.expired_at.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.expiry_date, self.expired_at)
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertEqual(self.token_obj.secret_hash, old_secret_hash)

    def test_ajax_rejects_past_expiry_without_redirect(self):
        old_prefix = self.token_obj.token_prefix
        old_secret_hash = self.token_obj.secret_hash
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": self.expired_at.strftime("%Y-%m-%dT%H:%M:%S")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["result"], "error")
        self.assertIn("future expiry date", response.json()["message"])
        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.expiry_date, self.expired_at)
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertEqual(self.token_obj.secret_hash, old_secret_hash)

    def test_ajax_updates_expiry_without_redirect(self):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["result"], "success")
        self.assertEqual(response.json()["message"], "API token expiry date updated.")
        self.assertEqual(response.json()["replacementToken"], None)
        self.assertIn("expiry", response.json())
        self.token_obj.refresh_from_db()
        self.assertEqual(
            timezone.localtime(self.token_obj.expiry_date).strftime(
                "%Y-%m-%dT%H:%M:%S"
            ),
            future_expiry.strftime("%Y-%m-%dT%H:%M:%S"),
        )

    def test_ajax_extending_token_rotation_returns_replacement_without_message(self):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = True
        config.save(update_fields=["token_extend_requires_rotation"])
        current_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = APIKey.objects.create_token(
            user=self.user,
            name="Active Token",
            expiry_date=current_expiry,
        )
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )

        response = self.client_auth.post(
            reverse("api:update_token_expiry", kwargs={"pk": token_obj.pk}),
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["result"], "success")
        self.assertTrue(APIKey.objects.is_valid(response.json()["replacementToken"]))
        self.assertFalse(APIKey.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "api-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_view_requires_login(self):
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_rejects_another_users_token(self):
        response = self.client_auth.post(
            self.other_uri,
            data={
                "expiry_date": (
                    timezone.localtime(timezone.now() + timedelta(days=14)).strftime(
                        "%Y-%m-%dT%H:%M:%S"
                    )
                )
            },
        )
        self.assertEqual(response.status_code, 302)
        self.other_token_obj.refresh_from_db()
        self.assertEqual(self.other_token_obj.expiry_date, self.expired_at)
        self.assertEqual(
            self.other_token_obj.token_prefix, self.other_token.split("_", 2)[1]
        )

    def test_rejects_revoked_token(self):
        response = self.client_auth.post(
            self.revoked_uri,
            data={
                "expiry_date": (
                    timezone.localtime(timezone.now() + timedelta(days=14)).strftime(
                        "%Y-%m-%dT%H:%M:%S"
                    )
                )
            },
        )

        self.assertRedirects(response, self.redirect_uri)
        self.revoked_token_obj.refresh_from_db()
        self.assertTrue(self.revoked_token_obj.revoked)
        self.assertEqual(self.revoked_token_obj.expiry_date, self.expired_at)
        self.assertEqual(
            self.revoked_token_obj.token_prefix, self.revoked_token.split("_", 2)[1]
        )


class ApiKeyCreateTests(TestCase):
    """Collection of tests for :view:`api:ApiKeyCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("api:ajax_create_token")
        cls.redirect_uri = reverse(
            "users:user_detail", kwargs={"username": cls.user.username}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "token_form.html")
        self.assertContains(response, 'class="resource-form-shell token-create-editor"')
        self.assertContains(response, "Create API token")
        self.assertContains(response, "Create API Token")

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(response.context["cancel_link"], self.redirect_uri)

    def test_post_data(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "name": "CreateView Test",
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )
        self.assertRedirects(response, self.redirect_uri)
        obj = APIKey.objects.get(name="CreateView Test")
        self.assertEqual(obj.user, self.user)

    def test_post_rejects_expiry_beyond_max_lifetime(self):
        expiry_date = (datetime.now() + timedelta(days=366)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        response = self.client_auth.post(
            self.uri,
            data={
                "name": "Too Long",
                "expiry_date": expiry_date,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(APIKey.objects.filter(name="Too Long").exists())

    def test_post_rejects_control_characters_in_name(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "name": "Bad Token\nForged log line",
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("name", response.context["form"].errors)
        self.assertFalse(
            APIKey.objects.filter(name="Bad Token\nForged log line").exists()
        )


class ServiceTokenRevokeTests(TestCase):
    """Collection of tests for :view:`api:ServiceTokenRevoke`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.other_user = UserFactory(password=PASSWORD)
        cls.principal = ServicePrincipal.objects.create(
            name="Mythic Sync", created_by=cls.user
        )
        cls.token_obj, cls.token = ServiceToken.objects.create_token(
            name="User's Service Token",
            created_by=cls.user,
            service_principal=cls.principal,
        )
        cls.other_principal = ServicePrincipal.objects.create(
            name="Other Mythic Sync", created_by=cls.other_user
        )
        cls.other_token_obj, cls.other_token = ServiceToken.objects.create_token(
            name="Other User's Service Token",
            created_by=cls.other_user,
            service_principal=cls.other_principal,
        )
        cls.uri = reverse(
            "api:ajax_revoke_service_token", kwargs={"pk": cls.token_obj.pk}
        )
        cls.other_uri = reverse(
            "api:ajax_revoke_service_token", kwargs={"pk": cls.other_token_obj.pk}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_view_uri_exists_at_desired_location(self):
        data = {"result": "success", "message": "Service token successfully revoked!"}
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(force_str(response.content), data)
        self.token_obj.refresh_from_db()
        self.assertTrue(self.token_obj.revoked)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_revoking_another_users_service_token(self):
        response = self.client_auth.post(self.other_uri)
        self.assertEqual(response.status_code, 302)


class ServiceTokenExpiryUpdateTests(TestCase):
    """Collection of tests for :view:`api:ServiceTokenExpiryUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.other_user = UserFactory(password=PASSWORD)
        cls.expired_at = timezone.now() - timedelta(days=1)
        cls.principal = ServicePrincipal.objects.create(
            name="External Integration", created_by=cls.user
        )
        cls.token_obj, cls.token = ServiceToken.objects.create_token(
            name="User's Service Token",
            created_by=cls.user,
            service_principal=cls.principal,
            expiry_date=cls.expired_at,
        )
        cls.other_principal = ServicePrincipal.objects.create(
            name="Other External Integration", created_by=cls.other_user
        )
        cls.other_token_obj, cls.other_token = ServiceToken.objects.create_token(
            name="Other User's Service Token",
            created_by=cls.other_user,
            service_principal=cls.other_principal,
            expiry_date=cls.expired_at,
        )
        cls.revoked_token_obj, cls.revoked_token = ServiceToken.objects.create_token(
            name="Revoked Service Token",
            created_by=cls.user,
            service_principal=cls.principal,
            expiry_date=cls.expired_at,
            revoked=True,
        )
        cls.uri = reverse(
            "api:update_service_token_expiry", kwargs={"pk": cls.token_obj.pk}
        )
        cls.other_uri = reverse(
            "api:update_service_token_expiry", kwargs={"pk": cls.other_token_obj.pk}
        )
        cls.revoked_uri = reverse(
            "api:update_service_token_expiry", kwargs={"pk": cls.revoked_token_obj.pk}
        )
        cls.redirect_uri = reverse(
            "users:user_detail", kwargs={"username": cls.user.username}
        )

    def setUp(self):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = False
        config.save(update_fields=["token_extend_requires_rotation"])
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_expired_service_token_future_expiry_extends_without_rotation_by_default(
        self,
    ):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )
        old_token = self.token
        old_prefix = self.token_obj.token_prefix
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        self.token_obj.refresh_from_db()
        self.assertEqual(
            timezone.localtime(self.token_obj.expiry_date).strftime(
                "%Y-%m-%dT%H:%M:%S"
            ),
            future_expiry.strftime("%Y-%m-%dT%H:%M:%S"),
        )
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertTrue(ServiceToken.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "service-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_extends_active_service_token_without_rotation_by_default(self):
        current_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = ServiceToken.objects.create_token(
            name="Active Service Token",
            created_by=self.user,
            service_principal=self.principal,
            expiry_date=current_expiry,
        )
        old_prefix = token_obj.token_prefix
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )

        response = self.client_auth.post(
            reverse("api:update_service_token_expiry", kwargs={"pk": token_obj.pk}),
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        token_obj.refresh_from_db()
        self.assertEqual(token_obj.token_prefix, old_prefix)
        self.assertTrue(ServiceToken.objects.is_valid(old_token))

    def test_extending_active_service_token_rotates_when_required_by_settings(self):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = True
        config.save(update_fields=["token_extend_requires_rotation"])
        current_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = ServiceToken.objects.create_token(
            name="Active Service Token",
            created_by=self.user,
            service_principal=self.principal,
            expiry_date=current_expiry,
        )
        old_prefix = token_obj.token_prefix
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )

        response = self.client_auth.post(
            reverse("api:update_service_token_expiry", kwargs={"pk": token_obj.pk}),
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        token_obj.refresh_from_db()
        self.assertNotEqual(token_obj.token_prefix, old_prefix)
        self.assertFalse(ServiceToken.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "service-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 1)
        self.assertTrue(ServiceToken.objects.is_valid(str(replacement_messages[0])))

    def test_expired_service_token_future_expiry_rotates_when_required_by_settings(
        self,
    ):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = True
        config.save(update_fields=["token_extend_requires_rotation"])
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )
        old_token = self.token
        old_prefix = self.token_obj.token_prefix
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
        )

        self.assertRedirects(response, self.redirect_uri)
        self.token_obj.refresh_from_db()
        self.assertEqual(
            timezone.localtime(self.token_obj.expiry_date).strftime(
                "%Y-%m-%dT%H:%M:%S"
            ),
            future_expiry.strftime("%Y-%m-%dT%H:%M:%S"),
        )
        self.assertNotEqual(self.token_obj.token_prefix, old_prefix)
        self.assertFalse(ServiceToken.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "service-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 1)
        self.assertTrue(ServiceToken.objects.is_valid(str(replacement_messages[0])))

    def test_regenerate_service_token_rejects_previous_token(self):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = ServiceToken.objects.create_token(
            name="Active Service Token",
            created_by=self.user,
            service_principal=self.principal,
            expiry_date=future_expiry,
        )
        old_prefix = token_obj.token_prefix

        response = self.client_auth.post(
            reverse("api:regenerate_service_token", kwargs={"pk": token_obj.pk}),
        )

        self.assertRedirects(response, self.redirect_uri)
        token_obj.refresh_from_db()
        self.assertNotEqual(token_obj.token_prefix, old_prefix)
        self.assertEqual(token_obj.expiry_date, future_expiry)
        self.assertFalse(ServiceToken.objects.is_valid(old_token))

    def test_ajax_regenerate_service_token_returns_replacement_token_without_redirect(
        self,
    ):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = ServiceToken.objects.create_token(
            name="Active Service Token",
            created_by=self.user,
            service_principal=self.principal,
            expiry_date=future_expiry,
        )
        old_prefix = token_obj.token_prefix

        response = self.client_auth.post(
            reverse("api:regenerate_service_token", kwargs={"pk": token_obj.pk}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["result"], "success")
        self.assertEqual(
            response.json()["message"],
            "Service token regenerated. Please record your new token value.",
        )
        self.assertTrue(
            ServiceToken.objects.is_valid(response.json()["replacementToken"])
        )
        token_obj.refresh_from_db()
        self.assertNotEqual(token_obj.token_prefix, old_prefix)
        self.assertEqual(token_obj.expiry_date, future_expiry)
        self.assertFalse(ServiceToken.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "service-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_regenerate_expired_service_token_is_rejected(self):
        old_prefix = self.token_obj.token_prefix
        old_secret_hash = self.token_obj.secret_hash
        response = self.client_auth.post(
            reverse("api:regenerate_service_token", kwargs={"pk": self.token_obj.pk}),
        )

        self.assertRedirects(response, self.redirect_uri)
        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertEqual(self.token_obj.secret_hash, old_secret_hash)
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "service-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)

    def test_ajax_regenerate_expired_service_token_is_rejected_without_redirect(self):
        old_prefix = self.token_obj.token_prefix
        old_secret_hash = self.token_obj.secret_hash
        response = self.client_auth.post(
            reverse("api:regenerate_service_token", kwargs={"pk": self.token_obj.pk}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["result"], "error")
        self.assertEqual(
            response.json()["message"],
            "Expired tokens must have expiry extended before regeneration.",
        )
        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertEqual(self.token_obj.secret_hash, old_secret_hash)

    def test_view_requires_login(self):
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_rejects_another_users_service_token(self):
        response = self.client_auth.post(
            self.other_uri,
            data={
                "expiry_date": (
                    timezone.localtime(timezone.now() + timedelta(days=14)).strftime(
                        "%Y-%m-%dT%H:%M:%S"
                    )
                )
            },
        )
        self.assertEqual(response.status_code, 302)
        self.other_token_obj.refresh_from_db()
        self.assertEqual(self.other_token_obj.expiry_date, self.expired_at)

    def test_rejects_revoked_service_token(self):
        response = self.client_auth.post(
            self.revoked_uri,
            data={
                "expiry_date": (
                    timezone.localtime(timezone.now() + timedelta(days=14)).strftime(
                        "%Y-%m-%dT%H:%M:%S"
                    )
                )
            },
        )

        self.assertRedirects(response, self.redirect_uri)
        self.revoked_token_obj.refresh_from_db()
        self.assertTrue(self.revoked_token_obj.revoked)
        self.assertEqual(self.revoked_token_obj.expiry_date, self.expired_at)

    def test_ajax_rejects_past_service_token_expiry_without_redirect(self):
        old_prefix = self.token_obj.token_prefix
        old_secret_hash = self.token_obj.secret_hash
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": self.expired_at.strftime("%Y-%m-%dT%H:%M:%S")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["result"], "error")
        self.assertIn("future expiry date", response.json()["message"])
        self.token_obj.refresh_from_db()
        self.assertEqual(self.token_obj.expiry_date, self.expired_at)
        self.assertEqual(self.token_obj.token_prefix, old_prefix)
        self.assertEqual(self.token_obj.secret_hash, old_secret_hash)

    def test_ajax_updates_service_token_expiry_without_redirect(self):
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )
        response = self.client_auth.post(
            self.uri,
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["result"], "success")
        self.assertEqual(
            response.json()["message"], "Service token expiry date updated."
        )
        self.assertEqual(response.json()["replacementToken"], None)
        self.assertIn("expiry", response.json())
        self.token_obj.refresh_from_db()
        self.assertEqual(
            timezone.localtime(self.token_obj.expiry_date).strftime(
                "%Y-%m-%dT%H:%M:%S"
            ),
            future_expiry.strftime("%Y-%m-%dT%H:%M:%S"),
        )

    def test_ajax_extending_service_token_rotation_returns_replacement_without_message(
        self,
    ):
        config = GeneralConfiguration.get_solo()
        config.token_extend_requires_rotation = True
        config.save(update_fields=["token_extend_requires_rotation"])
        current_expiry = timezone.localtime(timezone.now() + timedelta(days=7)).replace(
            microsecond=0
        )
        token_obj, old_token = ServiceToken.objects.create_token(
            name="Active Service Token",
            created_by=self.user,
            service_principal=self.principal,
            expiry_date=current_expiry,
        )
        future_expiry = timezone.localtime(timezone.now() + timedelta(days=14)).replace(
            microsecond=0
        )

        response = self.client_auth.post(
            reverse("api:update_service_token_expiry", kwargs={"pk": token_obj.pk}),
            data={"expiry_date": future_expiry.strftime("%Y-%m-%dT%H:%M:%S")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["result"], "success")
        self.assertTrue(
            ServiceToken.objects.is_valid(response.json()["replacementToken"])
        )
        self.assertFalse(ServiceToken.objects.is_valid(old_token))
        replacement_messages = [
            message
            for message in get_messages(response.wsgi_request)
            if "service-token" in message.tags and "replacement-token" in message.tags
        ]
        self.assertEqual(len(replacement_messages), 0)


class ServiceTokenCreateTests(TestCase):
    """Collection of tests for :view:`api:ServiceTokenCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.oplog = OplogFactory()
        cls.second_oplog = OplogFactory()
        ProjectAssignmentFactory(project=cls.oplog.project, operator=cls.user)
        ProjectAssignmentFactory(project=cls.second_oplog.project, operator=cls.user)
        cls.existing_principal = ServicePrincipal.objects.create(
            name="Mythic Sync", created_by=cls.user
        )
        cls.uri = reverse("api:ajax_create_service_token")
        cls.redirect_uri = reverse(
            "users:user_detail", kwargs={"username": cls.user.username}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_get_renders_create_form(self):
        response = self.client_auth.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "service_token_form.html")
        self.assertIn("cancel_link", response.context)
        self.assertEqual(response.context["cancel_link"], self.redirect_uri)
        self.assertContains(response, 'class="resource-form-shell token-create-editor"')
        self.assertContains(response, "Token identity")
        self.assertContains(response, "Service principal")
        self.assertContains(response, "Access scope")
        self.assertContains(response, "Create Service Token")

    def test_get_excludes_inactive_service_principals(self):
        inactive_principal = ServicePrincipal.objects.create(
            name="Retired Integration",
            active=False,
            created_by=self.user,
        )

        response = self.client_auth.get(self.uri)

        queryset = response.context["form"].fields["service_principal"].queryset
        self.assertIn(self.existing_principal, queryset)
        self.assertNotIn(inactive_principal, queryset)

    def test_get_oplog_choices_include_accessible_completed_projects(self):
        completed_project = self.oplog.project
        completed_project.complete = True
        completed_project.save(update_fields=["complete"])
        unassigned_oplog = OplogFactory()
        projectless_oplog = OplogFactory(project=None)

        for role in ("user", "manager", "admin"):
            with self.subTest(role=role):
                user = self.user if role == "user" else UserFactory(role=role)
                self.client_auth.force_login(user)

                response = self.client_auth.get(self.uri)

                self.assertEqual(response.status_code, 200)
                oplogs = list(response.context["form"].fields["oplog"].queryset)
                self.assertIn(self.second_oplog, oplogs)
                self.assertIn(self.oplog, oplogs)
                self.assertNotIn(projectless_oplog, oplogs)
                self.assertEqual(unassigned_oplog in oplogs, role != "user")

    def test_get_client_bulk_selector_excludes_inaccessible_clients(self):
        inaccessible_client = ClientFactory()

        response = self.client_auth.get(self.uri)

        queryset = response.context["form"].fields["clients"].queryset
        self.assertIn(self.oplog.project.client, queryset)
        self.assertIn(self.second_oplog.project.client, queryset)
        self.assertNotIn(inaccessible_client, queryset)

    def test_get_lists_projects_once_with_overlapping_access(self):
        project = self.oplog.project
        ClientInviteFactory(client=project.client, user=self.user)
        ProjectAssignmentFactory(project=project)

        response = self.client_auth.get(self.uri)

        queryset = response.context["form"].fields["projects"].queryset
        self.assertEqual(queryset.filter(pk=project.pk).count(), 1)

    def test_get_renders_token_list_filters_and_project_statuses(self):
        completed_project = self.oplog.project
        completed_project.complete = True
        completed_project.save(update_fields=["complete"])

        response = self.client_auth.get(self.uri)

        self.assertContains(response, 'aria-controls="id_oplog"', count=2)
        self.assertContains(response, 'aria-controls="id_projects"', count=2)
        self.assertContains(response, 'aria-controls="id_clients"')
        self.assertContains(response, "Filter log choices")
        self.assertContains(response, "Operation log", count=1)
        self.assertContains(response, "Operation Log Read/Write")
        self.assertContains(response, "Select a log")
        self.assertContains(response, "Filter project choices")
        self.assertContains(response, "Filter client choices")
        self.assertContains(response, "The choices below update as you type.", count=3)
        self.assertContains(response, "Clear filter")
        self.assertContains(response, "Reset filters")
        self.assertContains(response, '<option value="active" selected>Active</option>', count=2, html=True)
        self.assertContains(response, '<option value="">All projects</option>', count=2, html=True)
        for log, status in ((self.oplog, "completed"), (self.second_oplog, "active")):
            self.assertInHTML(
                format_html('<option value="{}" data-project-status="{}">{}</option>', log.pk, status, log),
                str(response.context["form"]["oplog"]),
            )
        for project, status in ((completed_project, "completed"), (self.second_oplog.project, "active")):
            self.assertInHTML(
                format_html('<option value="{}" data-project-status="{}">{}</option>', project.pk, status, project),
                str(response.context["form"]["projects"]),
            )

    def test_post_data(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Create Service Token",
                "new_service_principal_name": "Mythic Sync Prod",
                "oplog": self.oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )
        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="Create Service Token")
        self.assertEqual(obj.created_by, self.user)
        self.assertEqual(obj.get_allowed_oplog_id(), self.oplog.id)
        self.assertEqual(obj.service_principal.name, "Mythic Sync Prod")
        self.assertEqual(
            obj.service_principal.service_type, ServicePrincipal.ServiceType.INTEGRATION
        )

    def test_post_data_with_existing_service_principal(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Acme Assessment",
                "service_principal": self.existing_principal.id,
                "oplog": self.second_oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )
        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="Acme Assessment")
        self.assertEqual(obj.created_by, self.user)
        self.assertEqual(obj.service_principal, self.existing_principal)
        self.assertEqual(obj.get_allowed_oplog_id(), self.second_oplog.id)

    def test_post_data_creates_token_for_log_on_completed_project(self):
        project = self.oplog.project
        project.complete = True
        project.save(update_fields=["complete"])

        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Completed Project Token",
                "service_principal": self.existing_principal.id,
                "oplog": self.oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertRedirects(response, self.redirect_uri)
        token = ServiceToken.objects.get(name="Completed Project Token")
        self.assertEqual(token.get_allowed_oplog_id(), self.oplog.id)

    def test_post_data_reuses_existing_principal_name(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Beta Assessment",
                "new_service_principal_name": "mythic sync",
                "oplog": self.second_oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )
        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="Beta Assessment")
        self.assertEqual(obj.service_principal, self.existing_principal)

    def test_post_data_does_not_reuse_inactive_principal_name(self):
        inactive_principal = ServicePrincipal.objects.create(
            name="Retired Integration",
            active=False,
            created_by=self.user,
        )

        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Retired Integration Token",
                "new_service_principal_name": "retired integration",
                "oplog": self.second_oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="Retired Integration Token")
        self.assertNotEqual(obj.service_principal, inactive_principal)
        self.assertEqual(obj.service_principal.name, "retired integration")
        self.assertTrue(obj.service_principal.active)

    def test_post_data_for_completed_project_read_token(self):
        project = self.oplog.project
        project.complete = True
        project.save(update_fields=["complete"])

        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.PROJECT_READ,
                "name": "Project Reader",
                "service_principal": self.existing_principal.id,
                "projects": [self.oplog.project.id],
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )
        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="Project Reader")
        self.assertEqual(obj.service_principal, self.existing_principal)
        self.assertEqual(obj.get_allowed_project_id(), self.oplog.project.id)
        self.assertEqual(obj.get_allowed_project_ids(), [self.oplog.project.id])
        self.assertIsNone(obj.get_allowed_oplog_id())
        self.assertEqual(obj.get_token_preset(), ServiceTokenPreset.PROJECT_READ)

    def test_post_data_for_multi_project_read_token(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.PROJECT_READ,
                "name": "Multi-Project Reader",
                "service_principal": self.existing_principal.id,
                "projects": [self.oplog.project.id, self.second_oplog.project.id],
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )
        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="Multi-Project Reader")
        self.assertEqual(obj.service_principal, self.existing_principal)
        self.assertIsNone(obj.get_allowed_project_id())
        self.assertEqual(
            obj.get_allowed_project_ids(),
            sorted([self.oplog.project.id, self.second_oplog.project.id]),
        )
        self.assertIsNone(obj.get_allowed_oplog_id())
        self.assertEqual(obj.get_token_preset(), ServiceTokenPreset.PROJECT_READ)

    def test_post_data_for_client_project_read_token(self):
        first_client = ClientFactory(name="Bulk Client One")
        second_client = ClientFactory(name="Bulk Client Two")
        first_project = ProjectFactory(client=first_client)
        second_project = ProjectFactory(client=first_client)
        third_project = ProjectFactory(client=second_client)
        inaccessible_project = ProjectFactory(client=first_client)
        ProjectAssignmentFactory(project=first_project, operator=self.user)
        ProjectAssignmentFactory(project=second_project, operator=self.user)
        ProjectAssignmentFactory(project=third_project, operator=self.user)

        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.PROJECT_READ,
                "project_scope": ServiceTokenProjectScope.SELECTED_CLIENTS,
                "name": "Client Project Reader",
                "service_principal": self.existing_principal.id,
                "clients": [first_client.id, second_client.id],
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="Client Project Reader")
        self.assertEqual(
            obj.get_allowed_client_ids(),
            sorted([first_client.id, second_client.id]),
        )
        self.assertEqual(obj.get_allowed_project_ids(), [])
        self.assertEqual(
            obj.get_current_project_read_ids(),
            sorted([first_project.id, second_project.id, third_project.id]),
        )
        self.assertNotIn(inaccessible_project.id, obj.get_current_project_read_ids())
        self.assertEqual(obj.get_token_preset(), ServiceTokenPreset.PROJECT_READ)

    def test_post_data_rejects_inaccessible_project_ids(self):
        inaccessible_project = ProjectFactory()

        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.PROJECT_READ,
                "name": "Unauthorized Project Reader",
                "service_principal": self.existing_principal.id,
                "projects": [self.oplog.project.id, inaccessible_project.id],
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("projects", response.context["form"].errors)
        self.assertFalse(
            ServiceToken.objects.filter(name="Unauthorized Project Reader").exists()
        )

    def test_post_data_rejects_other_users_service_principal(self):
        other_user = UserFactory(password=PASSWORD)
        other_principal = ServicePrincipal.objects.create(
            name="Other User Principal",
            created_by=other_user,
        )

        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Unauthorized Principal Token",
                "service_principal": other_principal.id,
                "oplog": self.oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("service_principal", response.context["form"].errors)
        self.assertFalse(
            ServiceToken.objects.filter(name="Unauthorized Principal Token").exists()
        )

    def test_post_data_rejects_inactive_service_principal(self):
        inactive_principal = ServicePrincipal.objects.create(
            name="Retired Integration",
            active=False,
            created_by=self.user,
        )

        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Inactive Principal Token",
                "service_principal": inactive_principal.id,
                "oplog": self.oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("service_principal", response.context["form"].errors)
        self.assertFalse(
            ServiceToken.objects.filter(name="Inactive Principal Token").exists()
        )

    def test_post_data_for_all_accessible_project_read_token(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.PROJECT_READ,
                "project_scope": ServiceTokenProjectScope.ALL_ACCESSIBLE,
                "name": "All Accessible Project Reader",
                "service_principal": self.existing_principal.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )
        self.assertRedirects(response, self.redirect_uri)
        obj = ServiceToken.objects.get(name="All Accessible Project Reader")
        self.assertEqual(obj.service_principal, self.existing_principal)
        self.assertEqual(obj.get_allowed_project_ids(), [])
        self.assertTrue(obj.has_all_accessible_project_scope())
        self.assertIsNone(obj.get_allowed_oplog_id())
        self.assertEqual(obj.get_token_preset(), ServiceTokenPreset.PROJECT_READ)
        self.assertEqual(
            obj.get_scope_display(),
            "All Accessible Projects (Read-Only)",
        )

    def test_post_rejects_expiry_beyond_max_lifetime(self):
        expiry_date = (datetime.now() + timedelta(days=366)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Too Long Service Token",
                "service_principal": self.existing_principal.id,
                "oplog": self.oplog.id,
                "expiry_date": expiry_date,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            ServiceToken.objects.filter(name="Too Long Service Token").exists()
        )

    def test_post_rejects_control_characters_in_name(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Bad Service Token\r\nForged log line",
                "service_principal": self.existing_principal.id,
                "oplog": self.oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("name", response.context["form"].errors)
        self.assertFalse(
            ServiceToken.objects.filter(
                name="Bad Service Token\r\nForged log line"
            ).exists()
        )

    def test_post_rejects_control_characters_in_new_service_principal_name(self):
        response = self.client_auth.post(
            self.uri,
            data={
                "token_preset": ServiceTokenPreset.OPLOG_RW,
                "name": "Valid Service Token",
                "new_service_principal_name": "Bad Principal\nForged log line",
                "oplog": self.oplog.id,
                "expiry_date": datetime.now() + timedelta(days=1),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("new_service_principal_name", response.context["form"].errors)
        self.assertFalse(
            ServicePrincipal.objects.filter(
                name="Bad Principal\nForged log line"
            ).exists()
        )


class CheckEditPermissionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.finding = FindingFactory()
        cls.project = ProjectFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.manager = UserFactory(password=PASSWORD, role="manager")
        cls.admin = UserFactory(password=PASSWORD, role="admin")
        cls.uri = reverse("api:check_permissions")

    def setUp(self):
        self.client = Client()

    def collab_claims(self, *, model="finding", object_id=None):
        return {
            utils.COLLAB_MODEL_CLAIM: model,
            utils.COLLAB_OBJECT_ID_CLAIM: object_id or self.finding.id,
            utils.COLLAB_REPORT_ID_CLAIM: utils.COLLAB_NO_ID,
            utils.COLLAB_FINDING_ID_CLAIM: utils.COLLAB_NO_ID,
        }

    def headers(
        self,
        user,
        *,
        token_type=utils.COLLAB_JWT_TYPE,
        exp=None,
        collab_claims=None,
    ):
        extra_claims = collab_claims if token_type == utils.COLLAB_JWT_TYPE else None
        if extra_claims is None and token_type == utils.COLLAB_JWT_TYPE:
            extra_claims = self.collab_claims()
        _, token = utils.generate_jwt(
            user,
            exp=exp,
            token_type=token_type,
            extra_claims=extra_claims,
        )
        return {
            "Hasura-Action-Secret": ACTION_SECRET,
            "Authorization": f"Bearer {token}",
        }

    def login_headers(self, user):
        _, token = generate_user_jwt(user)
        return {
            "Hasura-Action-Secret": ACTION_SECRET,
            "Authorization": f"Bearer {token}",
        }

    def data(self, hasura_role="user", *, model="finding", object_id=None):
        return {
            "input": {
                "model": model,
                "id": object_id if object_id is not None else self.finding.id,
            },
            "session_variables": {"x-hasura-role": hasura_role},
        }

    def test_no_access_without_action_secret(self):
        headers = self.headers(self.manager)
        del headers["Hasura-Action-Secret"]
        response = self.client.post(
            self.uri, content_type="application/json", headers=headers, data=self.data()
        )
        self.assertEqual(response.status_code, 403)

        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=headers,
            data=self.data("admin"),
        )
        self.assertEqual(response.status_code, 403)

    def test_access_finding_disallowed(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user),
            data=self.data(),
        )
        self.assertEquals(response.status_code, 403, response.content)

    def test_access_finding_allowed(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.manager),
            data=self.data(),
        )
        self.assertEquals(response.status_code, 200, response.content)
        self.assertEqual(
            {key: response.json()[key] for key in ("username", "userId")},
            {"username": self.manager.username, "userId": self.manager.id},
        )
        self.assertGreater(response.json()["expiresAt"], timezone.now().timestamp())

    def test_access_project_allowed_with_matching_collab_scope(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(
                self.manager,
                collab_claims=self.collab_claims(
                    model="project",
                    object_id=self.project.id,
                ),
            ),
            data=self.data(model="project", object_id=self.project.id),
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_access_project_allowed_for_assigned_user_with_matching_collab_scope(self):
        ProjectAssignmentFactory(project=self.project, operator=self.user)

        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(
                self.user,
                collab_claims=self.collab_claims(
                    model="project",
                    object_id=self.project.id,
                ),
            ),
            data=self.data(model="project", object_id=self.project.id),
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_access_project_allowed_for_admin_with_matching_collab_scope(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(
                self.admin,
                collab_claims=self.collab_claims(
                    model="project",
                    object_id=self.project.id,
                ),
            ),
            data=self.data(model="project", object_id=self.project.id),
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_rejects_project_access_with_empty_collab_model_scope(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(
                self.manager,
                collab_claims={
                    utils.COLLAB_MODEL_CLAIM: "",
                    utils.COLLAB_OBJECT_ID_CLAIM: self.project.id,
                    utils.COLLAB_REPORT_ID_CLAIM: utils.COLLAB_NO_ID,
                    utils.COLLAB_FINDING_ID_CLAIM: utils.COLLAB_NO_ID,
                },
            ),
            data=self.data(model="project", object_id=self.project.id),
        )
        self.assertEqual(response.status_code, 403, response.content)

    def test_rejects_collab_jwt_for_different_object_scope(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(
                self.manager,
                collab_claims=self.collab_claims(object_id=self.finding.id + 1),
            ),
            data=self.data(),
        )
        self.assertEqual(response.status_code, 403, response.content)

    def test_rejects_collab_jwt_without_object_scope(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.manager, collab_claims={}),
            data=self.data(),
        )
        self.assertEqual(response.status_code, 403, response.content)

    def test_rejects_login_jwt(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.login_headers(self.manager),
            data=self.data(),
        )
        self.assertEqual(response.status_code, 401, response.content)

    def test_rejects_api_token(self):
        _, token = APIKey.objects.create_token(
            user=self.manager,
            name="Collab API Token",
        )

        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(),
        )

        self.assertEqual(response.status_code, 401, response.content)

    def test_rejects_expired_collab_jwt(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(
                self.manager,
                exp=timezone.now() - timedelta(hours=1),
            ),
            data=self.data(),
        )
        self.assertEqual(response.status_code, 401, response.content)

    def test_rejects_inactive_collab_jwt_user(self):
        self.manager.is_active = False
        self.manager.save(update_fields=["is_active"])
        try:
            response = self.client.post(
                self.uri,
                content_type="application/json",
                headers=self.headers(self.manager),
                data=self.data(),
            )
        finally:
            self.manager.is_active = True
            self.manager.save(update_fields=["is_active"])
        self.assertEqual(response.status_code, 401, response.content)

    def test_access_finding_not_found(self):
        data = self.data()
        data["input"]["id"] += 1024
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(
                self.manager,
                collab_claims=self.collab_claims(object_id=data["input"]["id"]),
            ),
            data=data,
        )
        self.assertEquals(response.status_code, 404, response.content)


class CollabTokenRefreshTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.finding = FindingFactory()
        cls.project = ProjectFactory()
        cls.report_finding = ReportFindingLinkFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.manager = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("api:collab_token_refresh")

    def setUp(self):
        self.client = Client()

    def post(self, *, model="finding", object_id=None, client=None, **headers):
        return (client or self.client).post(
            self.uri,
            content_type="application/json",
            data={
                "model": model,
                "id": object_id if object_id is not None else self.finding.id,
            },
            **headers,
        )

    def test_requires_authenticated_session(self):
        response = self.post()

        self.assertEqual(response.status_code, 401, response.content)

    def test_does_not_accept_collab_jwt_without_session(self):
        _, token = utils.generate_jwt(
            self.manager,
            token_type=utils.COLLAB_JWT_TYPE,
            extra_claims=utils.collab_jwt_claims("finding", self.finding),
        )

        response = self.post(HTTP_AUTHORIZATION=f"Bearer {token}")

        self.assertEqual(response.status_code, 401, response.content)

    def test_requires_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.manager)

        response = self.post(client=csrf_client)

        self.assertEqual(response.status_code, 403, response.content)

    def test_renews_exact_document_scope_for_editable_object(self):
        self.client.force_login(self.manager)

        response = self.post(
            model="report_finding_link",
            object_id=self.report_finding.id,
        )

        self.assertEqual(response.status_code, 200, response.content)
        payload = utils.get_jwt_payload(response.json()["token"])
        self.assertEqual(
            utils.get_jwt_type(response.json()["token"]), utils.COLLAB_JWT_TYPE
        )
        self.assertEqual(payload[utils.COLLAB_MODEL_CLAIM], "report_finding_link")
        self.assertEqual(
            payload[utils.COLLAB_OBJECT_ID_CLAIM],
            self.report_finding.id,
        )
        self.assertEqual(
            payload[utils.COLLAB_REPORT_ID_CLAIM],
            self.report_finding.report_id,
        )
        self.assertEqual(
            payload[utils.COLLAB_FINDING_ID_CLAIM],
            self.report_finding.id,
        )
        self.assertEqual(response.json()["expiresAt"], payload["exp"])
        self.assertLessEqual(
            payload["exp"],
            int((timezone.now() + utils.COLLAB_JWT_EXPIRATION_DELTA).timestamp()),
        )
        self.assertGreater(
            payload["exp"],
            int(timezone.now().timestamp()),
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_rechecks_permission_on_every_renewal(self):
        assignment = ProjectAssignmentFactory(
            project=self.project,
            operator=self.user,
        )
        self.client.force_login(self.user)

        allowed = self.post(model="project", object_id=self.project.id)
        assignment.delete()
        denied = self.post(model="project", object_id=self.project.id)

        self.assertEqual(allowed.status_code, 200, allowed.content)
        self.assertEqual(denied.status_code, 403, denied.content)

    def test_rejects_uneditable_object(self):
        self.client.force_login(self.user)

        response = self.post()

        self.assertEqual(response.status_code, 403, response.content)

    def test_rejects_unknown_model_and_invalid_id(self):
        self.client.force_login(self.manager)

        unknown_model = self.post(model="user")
        invalid_id = self.post(object_id=0)

        self.assertEqual(unknown_model.status_code, 400, unknown_model.content)
        self.assertEqual(invalid_id.status_code, 400, invalid_id.content)


class GetTagsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tags = {"severity:high", "att&ck:t1159"}
        cls.report_finding = ReportFindingLinkFactory(tags=list(cls.tags))
        cls.user = UserFactory(password=PASSWORD)
        cls.manager = UserFactory(password=PASSWORD, role="manager")
        cls.admin = UserFactory(password=PASSWORD, role="admin")
        cls.uri = reverse("api:graphql_get_tags")

    def setUp(self):
        self.client = Client()

    def headers(self, user):
        headers = {
            "Hasura-Action-Secret": ACTION_SECRET,
        }
        if user is not None:
            _, token = generate_user_jwt(user)
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def collab_headers(self, model=None, object_id=None):
        model = model or "report_finding_link"
        object_id = object_id or self.report_finding.id
        _, token = utils.generate_jwt(
            self.manager,
            token_type=utils.COLLAB_JWT_TYPE,
            extra_claims={
                utils.COLLAB_MODEL_CLAIM: model,
                utils.COLLAB_OBJECT_ID_CLAIM: object_id,
            },
        )
        return {
            "Hasura-Action-Secret": ACTION_SECRET,
            "Authorization": f"Bearer {token}",
        }

    def data(self, hasura_role="user", model=None, object_id=None):
        return {
            "input": {
                "model": model or "report_finding_link",
                "id": object_id or self.report_finding.id,
            },
            "session_variables": {"x-hasura-role": hasura_role},
        }

    def test_get_report_finding_tags_allowed_manager(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.manager),
            data=self.data(),
        )
        self.assertEquals(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(set(body["tags"]), self.tags)

    def test_get_report_finding_tags_not_allowed(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user),
            data=self.data(),
        )
        self.assertFalse(self.report_finding.user_can_view(self.user))
        self.assertEquals(response.status_code, 403, response.content)
        body = response.json()
        self.assertFalse("tags" in body, body)

    def test_get_report_finding_tags_allowed_authenticated_admin(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.admin),
            data=self.data(),
        )
        self.assertEquals(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body["tags"]), self.tags)

    def test_get_report_finding_tags_allowed_scoped_collab_token(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.collab_headers(),
            data=self.data(),
        )

        self.assertEquals(response.status_code, 200, response.content)
        self.assertEqual(set(response.json()["tags"]), self.tags)

    def test_get_report_finding_tags_rejects_collab_token_for_another_object(self):
        other_finding = ReportFindingLinkFactory(report=self.report_finding.report)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.collab_headers(object_id=other_finding.id),
            data=self.data(),
        )

        self.assertEquals(response.status_code, 403, response.content)
        self.assertNotIn("tags", response.json())

    def test_get_report_finding_tags_rejects_forged_admin_without_token(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(None),
            data=self.data("admin"),
        )

        self.assertEquals(response.status_code, 400)
        self.assertNotIn("tags", response.json())

    def test_get_report_finding_tags_ignores_forged_admin_role(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user),
            data=self.data("admin"),
        )

        self.assertEquals(response.status_code, 403)
        self.assertNotIn("tags", response.json())

    def test_get_report_finding_tags_allowed_project_service_token(self):
        token = create_project_read_service_token(
            self.user, self.report_finding.report.project
        )
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data("service"),
        )

        self.assertEquals(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(set(body["tags"]), self.tags)

    def test_get_report_finding_tags_rejects_other_project_service_token(self):
        other_project = ProjectFactory()
        token = create_project_read_service_token(self.user, other_project)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data("service"),
        )

        self.assertEquals(response.status_code, 404, response.content)
        self.assertNotIn("tags", response.json())

    def test_get_oplog_entry_tags_allowed_read_only_oplog_service_token(self):
        entry = OplogEntryFactory(tags=list(self.tags))
        token = create_oplog_read_service_token(self.user, entry.oplog_id)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(
                "service",
                model="oplog_entry",
                object_id=entry.id,
            ),
        )

        self.assertEquals(response.status_code, 200, response.content)
        self.assertEqual(set(response.json()["tags"]), self.tags)

    def test_get_oplog_entry_tags_rejects_other_oplog_service_token(self):
        entry = OplogEntryFactory(tags=list(self.tags))
        other_entry = OplogEntryFactory()
        token = create_oplog_read_service_token(self.user, other_entry.oplog_id)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(
                "service",
                model="oplog_entry",
                object_id=entry.id,
            ),
        )

        missing_response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(
                "service",
                model="oplog_entry",
                object_id=999999999,
            ),
        )

        self.assertEquals(response.status_code, 404, response.content)
        self.assertEquals(missing_response.status_code, 404, missing_response.content)
        self.assertEqual(response.json(), missing_response.json())
        self.assertNotIn("tags", response.json())


class SetTagsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tags = {"severity:high", "att&ck:t1159"}
        cls.report_finding = ReportFindingLinkFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.manager = UserFactory(password=PASSWORD, role="manager")
        cls.admin = UserFactory(password=PASSWORD, role="admin")
        cls.uri = reverse("api:graphql_set_tags")

    def setUp(self):
        self.client = Client()

    def headers(self, user):
        headers = {
            "Hasura-Action-Secret": ACTION_SECRET,
        }
        if user is not None:
            _, token = generate_user_jwt(user)
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def collab_headers(self, model=None, object_id=None):
        model = model or "report_finding_link"
        object_id = object_id or self.report_finding.id
        _, token = utils.generate_jwt(
            self.manager,
            token_type=utils.COLLAB_JWT_TYPE,
            extra_claims={
                utils.COLLAB_MODEL_CLAIM: model,
                utils.COLLAB_OBJECT_ID_CLAIM: object_id,
            },
        )
        return {
            "Hasura-Action-Secret": ACTION_SECRET,
            "Authorization": f"Bearer {token}",
        }

    def data(self, tags, hasura_role="user", model=None, object_id=None):
        v = {
            "input": {
                "model": model or "report_finding_link",
                "id": object_id or self.report_finding.id,
                "tags": list(tags),
            },
            "session_variables": {"x-hasura-role": hasura_role},
        }
        return v

    def test_set_report_finding_tags_allowed_manager(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.manager),
            data=self.data(self.tags),
        )
        self.assertEquals(response.status_code, 200)
        self.report_finding.refresh_from_db()
        self.assertEqual(
            set(self.report_finding.tags.names()), self.tags, response.content
        )

    def test_set_report_finding_tags_allowed_scoped_collab_token(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.collab_headers(),
            data=self.data(self.tags),
        )

        self.assertEquals(response.status_code, 200, response.content)
        self.report_finding.refresh_from_db()
        self.assertEqual(set(self.report_finding.tags.names()), self.tags)

    def test_set_report_finding_tags_rejects_collab_token_for_another_object(self):
        other_finding = ReportFindingLinkFactory(report=self.report_finding.report)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.collab_headers(object_id=other_finding.id),
            data=self.data(self.tags),
        )

        self.assertEquals(response.status_code, 403, response.content)
        self.report_finding.refresh_from_db()
        self.assertEqual(set(self.report_finding.tags.names()), set())

    def test_set_report_finding_tags_not_allowed(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user),
            data=self.data(self.tags),
        )
        self.assertEquals(response.status_code, 403, response.content)
        self.report_finding.refresh_from_db()
        self.assertEqual(set(self.report_finding.tags.names()), set())

    def test_set_report_finding_tags_allowed_authenticated_admin(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.admin),
            data=self.data(self.tags),
        )
        self.assertEquals(response.status_code, 200)
        self.report_finding.refresh_from_db()
        self.assertEqual(set(self.report_finding.tags.names()), self.tags)

    def test_set_report_finding_tags_rejects_forged_admin_without_token(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(None),
            data=self.data(self.tags, "admin"),
        )

        self.assertEquals(response.status_code, 400)
        self.report_finding.refresh_from_db()
        self.assertEqual(set(self.report_finding.tags.names()), set())

    def test_set_report_finding_tags_ignores_forged_admin_role(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user),
            data=self.data(self.tags, "admin"),
        )

        self.assertEquals(response.status_code, 403)
        self.report_finding.refresh_from_db()
        self.assertEqual(set(self.report_finding.tags.names()), set())

    def test_set_oplog_entry_tags_allowed_oplog_service_token(self):
        entry = OplogEntryFactory()
        token = create_oplog_rw_service_token(self.user, entry.oplog_id)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(
                self.tags,
                "service",
                model="oplog_entry",
                object_id=entry.id,
            ),
        )

        self.assertEquals(response.status_code, 200, response.content)
        entry.refresh_from_db()
        self.assertEqual(set(entry.tags.names()), self.tags)

    def test_set_oplog_entry_tags_rejects_read_only_service_token(self):
        entry = OplogEntryFactory()
        token = create_oplog_read_service_token(self.user, entry.oplog_id)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(
                self.tags,
                "service",
                model="oplog_entry",
                object_id=entry.id,
            ),
        )

        self.assertEquals(response.status_code, 403, response.content)
        entry.refresh_from_db()
        self.assertEqual(set(entry.tags.names()), set())

    def test_set_oplog_entry_tags_rejects_other_oplog_service_token(self):
        entry = OplogEntryFactory()
        other_entry = OplogEntryFactory()
        token = create_oplog_rw_service_token(self.user, other_entry.oplog_id)
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(
                self.tags,
                "service",
                model="oplog_entry",
                object_id=entry.id,
            ),
        )

        missing_response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data(
                self.tags,
                "service",
                model="oplog_entry",
                object_id=999999999,
            ),
        )

        self.assertEquals(response.status_code, 404, response.content)
        self.assertEquals(missing_response.status_code, 404, missing_response.content)
        self.assertEqual(response.json(), missing_response.json())
        entry.refresh_from_db()
        self.assertEqual(set(entry.tags.names()), set())


class ObjectsByTagTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.report_finding = ReportFindingLinkFactory()
        cls.report_finding.tags.set({"severity:high", "att&ck:t1159"})
        cls.report_finding.save()

        cls.user = UserFactory(password=PASSWORD)
        cls.user_with_access = UserFactory(password=PASSWORD)
        cls.user_with_access_assignment = ProjectAssignmentFactory(
            project=cls.report_finding.report.project,
            operator=cls.user_with_access,
        )
        cls.manager = UserFactory(password=PASSWORD, role="manager")
        cls.admin = UserFactory(password=PASSWORD, role="admin")
        cls.uri = reverse("api:graphql_objects_by_tag", args=["report_finding_link"])

    def setUp(self):
        self.client = Client()

    def headers(self, user):
        headers = {
            "Hasura-Action-Secret": ACTION_SECRET,
        }
        if user is not None:
            _, token = generate_user_jwt(user)
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def data(self, tag, hasura_role="user"):
        v = {"input": {"tag": tag}, "session_variables": {"x-hasura-role": hasura_role}}
        return v

    def test_get_anonymous_no_results(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(None),
            data=self.data("severity:high", hasura_role="public"),
        )
        self.assertEquals(response.status_code, 400)

    def test_get_user_no_results(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user),
            data=self.data("severity:high"),
        )
        self.assertEquals(response.status_code, 200)
        self.assertJSONEqual(response.content, [])

    def test_get_user_ignores_forged_admin_role(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user),
            data=self.data("severity:high", hasura_role="admin"),
        )

        self.assertEquals(response.status_code, 200)
        self.assertJSONEqual(response.content, [])

    def test_get_user_with_access_results(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.user_with_access),
            data=self.data("severity:high"),
        )
        self.assertEquals(response.status_code, 200)
        self.assertJSONEqual(response.content, [{"id": self.report_finding.pk}])

    def test_get_project_service_token_results_are_project_scoped(self):
        other_report_finding = ReportFindingLinkFactory(tags=["severity:high"])
        token = create_project_read_service_token(
            self.user, self.report_finding.report.project
        )
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data("severity:high", hasura_role="service"),
        )

        self.assertEquals(response.status_code, 200)
        self.assertEqual(response.json(), [{"id": self.report_finding.pk}])
        self.assertNotIn({"id": other_report_finding.pk}, response.json())

    def test_get_project_service_token_can_query_library_findings_by_tag(self):
        finding = FindingFactory(tags=["library:useful"])
        token = create_project_read_service_token(
            self.user, self.report_finding.report.project
        )
        response = self.client.post(
            reverse("api:graphql_objects_by_tag", args=["finding"]),
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data("library:useful", hasura_role="service"),
        )

        self.assertEquals(response.status_code, 200)
        self.assertJSONEqual(response.content, [{"id": finding.pk}])

    def test_get_oplog_service_token_can_query_own_oplog_entries_by_tag(self):
        oplog = OplogFactory()
        entry = OplogEntryFactory(oplog_id=oplog, tags=["activity:interesting"])
        other_entry = OplogEntryFactory(tags=["activity:interesting"])
        token = create_oplog_read_service_token(self.user, oplog)

        response = self.client.post(
            reverse("api:graphql_objects_by_tag", args=["oplog_entry"]),
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data("activity:interesting", hasura_role="service"),
        )

        self.assertEquals(response.status_code, 200)
        self.assertEqual(response.json(), [{"id": entry.pk}])
        self.assertNotIn({"id": other_entry.pk}, response.json())

    def test_get_oplog_service_token_cannot_query_project_objects_by_tag(self):
        token = create_oplog_read_service_token(self.user, OplogFactory())

        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers={
                "Hasura-Action-Secret": ACTION_SECRET,
                "Authorization": f"Bearer {token}",
            },
            data=self.data("severity:high", hasura_role="service"),
        )

        self.assertEquals(response.status_code, HTTPStatus.FORBIDDEN)

    def test_get_manager_results(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.manager),
            data=self.data("severity:high"),
        )
        self.assertEquals(response.status_code, 200)
        self.assertJSONEqual(response.content, [{"id": self.report_finding.pk}])

    def test_get_manager_no_results(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.manager),
            data=self.data("thistagdoesnotexist!"),
        )
        self.assertEquals(response.status_code, 200)
        self.assertJSONEqual(response.content, [])

    def test_get_authenticated_admin_results(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(self.admin),
            data=self.data("severity:high"),
        )
        self.assertEquals(response.status_code, 200)
        self.assertJSONEqual(response.content, [{"id": self.report_finding.pk}])

    def test_get_rejects_forged_admin_without_token(self):
        response = self.client.post(
            self.uri,
            content_type="application/json",
            headers=self.headers(None),
            data=self.data("severity:high", hasura_role="admin"),
        )

        self.assertEquals(response.status_code, 400)


class GraphqlDownloadEvidenceViewTests(TestCase):
    """Collection of tests for :view:`api.GraphqlDownloadEvidence`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD, role="user", is_active=True)
        cls.manager = UserFactory(password=PASSWORD, role="manager", is_active=True)
        cls.other_user = UserFactory(password=PASSWORD, role="user", is_active=True)

        cls.project = ProjectFactory()
        cls.report = ReportFactory(project=cls.project)
        cls.finding = ReportFindingLinkFactory(report=cls.report)

        # Create evidence with finding
        cls.evidence = EvidenceFactory(report=cls.report)

        # Create evidence without finding but with report
        cls.evidence_with_report = EvidenceFactory(report=cls.report)

        # Create project assignment for user (not for manager - they don't need it)
        cls.assignment = ProjectAssignmentFactory(
            project=cls.project, operator=cls.user
        )

        cls.uri = reverse("api:graphql_download_evidence")

    def setUp(self):
        self.client = Client()

        # Generate JWT tokens using utils.generate_jwt
        _, self.user_token = generate_user_jwt(self.user)
        _, self.manager_token = generate_user_jwt(self.manager)
        _, self.other_user_token = generate_user_jwt(self.other_user)

    def test_download_rejects_legacy_path_owned_by_another_report(self):
        other_evidence = EvidenceFactory()
        Evidence.objects.filter(pk=self.evidence.pk).update(document=other_evidence.document.name)

        response = self.client.post(
            self.uri,
            {"input": {"evidenceId": self.evidence.id}},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(response.json()["extensions"]["code"], "EvidenceFileNotFound")

    def test_download_evidence_unauthorized_no_secret(self):
        """Test that request without action secret is rejected."""
        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
        )

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        result = {
            "message": "Unauthorized access method",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_unauthorized_wrong_secret(self):
        """Test that request with wrong action secret is rejected."""
        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET="wrong_secret",
        )

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        result = {
            "message": "Unauthorized access method",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_no_token(self):
        """Test that request without JWT token is rejected."""
        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        result = {
            "message": "No ``Authorization`` header found",
            "extensions": {
                "code": "AuthenticationMissing",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_invalid_token(self):
        """Test that request with invalid JWT token is rejected."""
        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer invalid_token",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        result = {
            "message": "Received invalid authentication token",
            "extensions": {
                "code": "AuthenticationInvalid",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_missing_id(self):
        """Test that request without evidence ID is rejected."""
        data = {"input": {}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        result = {
            "message": "Missing all required inputs",
            "extensions": {
                "code": "InvalidRequestBody",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_not_found(self):
        """Test that request for non-existent evidence returns 404."""
        data = {"input": {"evidenceId": 99999}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        result = {
            "message": "Evidence not found",
            "extensions": {
                "code": "EvidenceNotFound",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_forbidden_no_project_access(self):
        """Test that user without project access cannot download evidence."""
        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.other_user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        result = {
            "message": "Unauthorized access",
            "extensions": {
                "code": "Unauthorized",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_success_returns_both_url_and_base64(self):
        """Test successful evidence download returns both URL and base64."""
        test_content = b"Test evidence content"

        self.evidence.document.save(
            "test_evidence.txt", ContentFile(test_content), save=True
        )

        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)

        result = response.json()
        self.assertEqual(result["evidenceId"], self.evidence.id)
        self.assertEqual(result["filename"], self.evidence.filename)
        self.assertEqual(result["friendlyName"], self.evidence.friendly_name)
        self.assertIn("downloadUrl", result)
        self.assertIn(str(self.evidence.id), result["downloadUrl"])
        self.assertIn("fileBase64", result)

        # Verify base64 content
        decoded_content = base64.b64decode(result["fileBase64"])
        self.assertEqual(decoded_content, test_content)

    def test_download_evidence_with_project_service_token(self):
        """Test that a project-scoped service token can download in-scope evidence."""
        test_content = b"Service token evidence content"
        self.evidence.document.save(
            "service_token_evidence.txt", ContentFile(test_content), save=True
        )
        token = create_project_read_service_token(self.user, self.project)
        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        decoded_content = base64.b64decode(response.json()["fileBase64"])
        self.assertEqual(decoded_content, test_content)

    def test_download_evidence_success_with_report(self):
        """Test successful evidence download for evidence with report only."""
        test_content = b"Report evidence content"

        self.evidence_with_report.document.save(
            "report_evidence.txt", ContentFile(test_content), save=True
        )

        data = {"input": {"evidenceId": self.evidence_with_report.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)

        result = response.json()
        self.assertEqual(result["evidenceId"], self.evidence_with_report.id)
        self.assertIn("downloadUrl", result)
        self.assertIn("fileBase64", result)

    def test_download_evidence_manager_access(self):
        """Test that manager can download evidence from any project."""
        test_content = b"Manager test content"

        self.evidence.document.save(
            "manager_test.txt", ContentFile(test_content), save=True
        )

        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.manager_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        result = response.json()
        self.assertEqual(result["evidenceId"], self.evidence.id)
        self.assertIn("downloadUrl", result)
        self.assertIn("fileBase64", result)

    def test_download_evidence_file_not_found(self):
        """Test that missing file returns 404."""
        # Create evidence with a file that we'll delete
        evidence = EvidenceFactory(report=self.report)
        evidence.document.save(
            "temp_file.txt", ContentFile(b"temporary content"), save=True
        )

        # Get the file path and delete the physical file (but keep the DB record)
        file_path = evidence.document.path
        if os.path.exists(file_path):
            os.remove(file_path)

        data = {"input": {"evidenceId": evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        result = {
            "message": "Evidence file not found on server",
            "extensions": {
                "code": "EvidenceFileNotFound",
            },
        }
        self.assertJSONEqual(force_str(response.content), result)

    def test_download_evidence_oversized_file_rejected(self):
        """Test that evidence files exceeding GHOSTWRITER_MAX_FILE_SIZE are rejected with 413."""
        # Django Imports
        from django.test import override_settings

        evidence = EvidenceFactory(report=self.report)
        evidence.document.save(
            "oversize_evidence.txt", ContentFile(b"some content"), save=True
        )

        data = {"input": {"evidenceId": evidence.id}}

        # Set the limit to 1 byte so any real file exceeds it
        with override_settings(GHOSTWRITER_MAX_FILE_SIZE=1):
            response = self.client.post(
                self.uri,
                json.dumps(data),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
                HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
            )

        self.assertEqual(response.status_code, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        self.assertEqual(response.json()["extensions"]["code"], "FileTooLargeForInline")

    def test_download_evidence_with_forwarded_ip(self):
        """Test that request with forwarded IP header is handled correctly."""
        test_content = b"Forwarded IP test content"

        self.evidence.document.save(
            "forwarded_test.txt", ContentFile(test_content), save=True
        )

        data = {"input": {"evidenceId": self.evidence.id}}

        response = self.client.post(
            self.uri,
            json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
            HTTP_X_FORWARDED_FOR="192.168.1.1",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        result = response.json()
        self.assertEqual(result["evidenceId"], self.evidence.id)
        self.assertIn("downloadUrl", result)
        self.assertIn("fileBase64", result)


class GraphqlGenerateOplogTokenTests(TestCase):
    """Collection of tests for :view:`api.GraphqlGenerateOplogToken`."""

    default_token_name = "Fault Line Oplog token"

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD, role="user", is_active=True)
        cls.other_user = UserFactory(password=PASSWORD, role="user", is_active=True)
        cls.project = ProjectFactory()
        cls.oplog = OplogFactory(project=cls.project)
        ProjectAssignmentFactory(project=cls.project, operator=cls.user)
        cls.user_api_key, cls.user_token = APIKey.objects.create_token(
            user=cls.user,
            name="Oplog token API key",
        )
        cls.uri = reverse("api:graphql_generate_oplog_token")

    def setUp(self):
        self.client = Client()

    def post_action_input(self, token, action_input):
        return self.client.post(
            self.uri,
            json.dumps({"input": action_input}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

    def generate_token(
        self,
        token,
        oplog_id,
        service_principal_name="Fault Line",
        token_name=None,
        expiry_date=None,
    ):
        action_input = {
            "oplogId": oplog_id,
            "servicePrincipalName": service_principal_name,
            "tokenName": (
                self.default_token_name if token_name is None else token_name
            ),
        }
        if expiry_date is not None:
            action_input["expiryDate"] = expiry_date
        return self.post_action_input(
            token,
            action_input,
        )

    def test_creates_requested_principal_and_read_create_update_token_for_editable_oplog(
        self,
    ):
        token_name = "Operation Automation Oplog writer"
        response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            service_principal_name="Operation Automation",
            token_name=token_name,
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        token_value = response.json()["token"]
        token = ServiceToken.objects.get_valid_from_token(token_value)
        self.assertEqual(token.created_by, self.user)
        self.assertEqual(token.name, token_name)
        self.assertEqual(token.service_principal.name, "Operation Automation")
        self.assertEqual(token.service_principal.created_by, self.user)
        self.assertEqual(
            token.service_principal.service_type,
            ServicePrincipal.ServiceType.INTEGRATION,
        )
        self.assertEqual(
            set(
                token.permissions.values_list("resource_type", "resource_id", "action")
            ),
            {
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.READ,
                ),
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.CREATE,
                ),
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.UPDATE,
                ),
            },
        )

    def test_defaults_expiry_to_the_oplogs_project_end_date(self):
        project_end_date = timezone.localdate() + timedelta(days=30)
        self.project.end_date = project_end_date
        self.project.save(update_fields=["end_date"])

        response = self.generate_token(self.user_token, self.oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        token = ServiceToken.objects.get_valid_from_token(response.json()["token"])
        self.assertEqual(
            token.expiry_date,
            timezone.make_aware(datetime.combine(project_end_date, time.max)),
        )

    def test_requested_expiry_overrides_project_end_date_on_reused_token(self):
        first_response = self.generate_token(self.user_token, self.oplog.pk)
        first_token = ServiceToken.objects.get_valid_from_token(
            first_response.json()["token"]
        )
        requested_expiry_date = timezone.localdate() + timedelta(days=7)

        response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            expiry_date=requested_expiry_date.isoformat(),
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        token = ServiceToken.objects.get_valid_from_token(response.json()["token"])
        self.assertEqual(token.pk, first_token.pk)
        self.assertEqual(
            token.expiry_date,
            timezone.make_aware(datetime.combine(requested_expiry_date, time.max)),
        )

    def test_caps_default_expiry_at_the_maximum_lifetime(self):
        self.project.end_date = timezone.localdate() + timedelta(days=2)
        self.project.save(update_fields=["end_date"])
        max_expiry_date = timezone.now() + timedelta(days=1)

        with patch.object(
            GeneralConfiguration,
            "token_max_expiry_date",
            return_value=max_expiry_date,
        ):
            response = self.generate_token(self.user_token, self.oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        token = ServiceToken.objects.get_valid_from_token(response.json()["token"])
        self.assertEqual(token.expiry_date, max_expiry_date)

    def test_rejects_requested_expiry_beyond_the_maximum_lifetime(self):
        general_config = GeneralConfiguration.get_solo()
        general_config.token_max_lifetime_days = 1
        general_config.save(update_fields=["token_max_lifetime_days"])
        requested_expiry_date = timezone.localdate() + timedelta(days=2)

        response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            expiry_date=requested_expiry_date.isoformat(),
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["extensions"]["code"], "InvalidExpiryDate")
        self.assertFalse(ServicePrincipal.objects.exists())

    def test_rejects_malformed_requested_expiry_date(self):
        response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            expiry_date="not-a-date",
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["extensions"]["code"], "InvalidExpiryDate")
        self.assertFalse(ServicePrincipal.objects.exists())

    def test_rejects_session_jwt_even_when_user_can_edit_oplog(self):
        _, session_token = generate_user_jwt(self.user)

        response = self.generate_token(session_token, self.oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(response.json()["extensions"]["code"], "Unauthorized")
        self.assertFalse(ServicePrincipal.objects.filter(created_by=self.user).exists())

    def test_rejects_user_without_edit_access_without_disclosing_oplog(self):
        _, other_token = APIKey.objects.create_token(
            user=self.other_user,
            name="Other user API token",
        )

        response = self.generate_token(other_token, self.oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(response.json()["extensions"]["code"], "Unauthorized")
        self.assertFalse(
            ServicePrincipal.objects.filter(created_by=self.other_user).exists()
        )

    def test_rejects_oplog_without_a_project(self):
        unassociated_oplog = OplogFactory(project=None)

        response = self.generate_token(self.user_token, unassociated_oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(response.json()["extensions"]["code"], "Unauthorized")
        self.assertFalse(ServicePrincipal.objects.exists())

    def test_creates_principal_when_only_inactive_name_matches(self):
        principal = ServicePrincipal.objects.create(
            name="Fault Line",
            created_by=self.user,
            active=False,
        )

        response = self.generate_token(self.user_token, self.oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(
            ServicePrincipal.objects.filter(
                name="Fault Line", created_by=self.user
            ).count(),
            2,
        )
        issued_token = ServiceToken.objects.get_valid_from_token(
            response.json()["token"]
        )
        self.assertNotEqual(issued_token.service_principal, principal)
        self.assertTrue(issued_token.service_principal.active)
        self.assertEqual(
            issued_token.service_principal.service_type,
            ServicePrincipal.ServiceType.INTEGRATION,
        )

    def test_rejects_malformed_inputs(self):
        invalid_inputs = (
            ("not-an-oplog-id", "Fault Line", self.default_token_name),
            (self.oplog.pk, "", self.default_token_name),
            (self.oplog.pk, "invalid\nprincipal", self.default_token_name),
            (self.oplog.pk, "a" * 256, self.default_token_name),
            (self.oplog.pk, "Fault Line", ""),
            (self.oplog.pk, "Fault Line", "invalid\ntoken name"),
            (self.oplog.pk, "Fault Line", "a" * 256),
        )

        for oplog_id, service_principal_name, token_name in invalid_inputs:
            with self.subTest(
                oplog_id=oplog_id,
                service_principal_name=service_principal_name,
                token_name=token_name,
            ):
                response = self.generate_token(
                    self.user_token,
                    oplog_id,
                    service_principal_name=service_principal_name,
                    token_name=token_name,
                )

                self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
                self.assertEqual(
                    response.json()["extensions"]["code"], "InvalidRequestBody"
                )
        self.assertFalse(ServicePrincipal.objects.exists())

    def test_requires_a_token_name(self):
        response = self.post_action_input(
            self.user_token,
            {
                "oplogId": self.oplog.pk,
                "servicePrincipalName": "Fault Line",
            },
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["extensions"]["code"], "InvalidRequestBody")
        self.assertFalse(ServicePrincipal.objects.exists())

    def test_reuses_the_requesting_users_active_principal_case_insensitively(self):
        principal = ServicePrincipal.objects.create(
            name="Operation Automation",
            created_by=self.user,
        )

        response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            service_principal_name="operation automation",
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        token = ServiceToken.objects.get_valid_from_token(response.json()["token"])
        self.assertEqual(token.service_principal, principal)
        self.assertEqual(
            ServicePrincipal.objects.filter(created_by=self.user).count(), 1
        )

    def test_rotates_existing_unexpired_token_without_creating_another(self):
        first_response = self.generate_token(self.user_token, self.oplog.pk)
        first_token_value = first_response.json()["token"]
        first_token = ServiceToken.objects.get_valid_from_token(first_token_value)

        second_response = self.generate_token(self.user_token, self.oplog.pk)

        self.assertEqual(second_response.status_code, HTTPStatus.OK)
        second_token_value = second_response.json()["token"]
        second_token = ServiceToken.objects.get_valid_from_token(second_token_value)
        self.assertEqual(second_token.pk, first_token.pk)
        self.assertNotEqual(second_token_value, first_token_value)
        self.assertFalse(ServiceToken.objects.is_valid(first_token_value))
        self.assertEqual(
            ServiceToken.objects.filter(
                service_principal=second_token.service_principal,
                created_by=self.user,
            ).count(),
            1,
        )

    def test_upgrades_and_rotates_legacy_read_create_token_without_creating_another(
        self,
    ):
        principal = ServicePrincipal.objects.create(
            name="Fault Line",
            created_by=self.user,
        )
        legacy_token, legacy_token_value = ServiceToken.objects.create_token(
            name=self.default_token_name,
            created_by=self.user,
            service_principal=principal,
            permissions=[
                {
                    "resource_type": ServiceTokenPermission.ResourceType.OPLOG,
                    "resource_id": self.oplog.pk,
                    "action": ServiceTokenPermission.Action.READ,
                },
                {
                    "resource_type": ServiceTokenPermission.ResourceType.OPLOG,
                    "resource_id": self.oplog.pk,
                    "action": ServiceTokenPermission.Action.CREATE,
                },
            ],
        )

        response = self.generate_token(self.user_token, self.oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        upgraded_token = ServiceToken.objects.get_valid_from_token(
            response.json()["token"]
        )
        self.assertEqual(upgraded_token.pk, legacy_token.pk)
        self.assertFalse(ServiceToken.objects.is_valid(legacy_token_value))
        self.assertEqual(
            set(
                upgraded_token.permissions.values_list(
                    "resource_type", "resource_id", "action"
                )
            ),
            {
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.READ,
                ),
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.CREATE,
                ),
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.UPDATE,
                ),
            },
        )

    def test_token_name_distinguishes_intentionally_separate_tokens(self):
        first_response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            token_name="Fault Line Oplog entries",
        )
        second_response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            token_name="Fault Line Oplog recordings",
        )

        self.assertEqual(first_response.status_code, HTTPStatus.OK)
        self.assertEqual(second_response.status_code, HTTPStatus.OK)
        first_token = ServiceToken.objects.get_valid_from_token(
            first_response.json()["token"]
        )
        second_token = ServiceToken.objects.get_valid_from_token(
            second_response.json()["token"]
        )
        self.assertNotEqual(first_token.pk, second_token.pk)
        self.assertEqual(first_token.name, "Fault Line Oplog entries")
        self.assertEqual(second_token.name, "Fault Line Oplog recordings")

    def test_does_not_rotate_a_token_with_broader_permissions(self):
        principal = ServicePrincipal.objects.create(
            name="Fault Line",
            created_by=self.user,
        )
        broader_token, broader_token_value = ServiceToken.objects.create_token(
            name=self.default_token_name,
            created_by=self.user,
            service_principal=principal,
            permissions=ServiceToken.build_permissions_for_preset(
                ServiceTokenPreset.OPLOG_RW,
                oplog_id=self.oplog.pk,
            ),
        )

        response = self.generate_token(self.user_token, self.oplog.pk)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        issued_token = ServiceToken.objects.get_valid_from_token(
            response.json()["token"]
        )
        self.assertNotEqual(issued_token.pk, broader_token.pk)
        self.assertTrue(ServiceToken.objects.is_valid(broader_token_value))
        self.assertEqual(
            set(
                issued_token.permissions.values_list(
                    "resource_type", "resource_id", "action"
                )
            ),
            {
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.READ,
                ),
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.CREATE,
                ),
                (
                    ServiceTokenPermission.ResourceType.OPLOG,
                    self.oplog.pk,
                    ServiceTokenPermission.Action.UPDATE,
                ),
            },
        )

    def test_creates_a_new_token_after_the_existing_token_expires(self):
        first_response = self.generate_token(self.user_token, self.oplog.pk)
        first_token = ServiceToken.objects.get_valid_from_token(
            first_response.json()["token"]
        )
        first_token.expiry_date = timezone.now() - timedelta(seconds=1)
        first_token.save(update_fields=["expiry_date"])

        second_response = self.generate_token(self.user_token, self.oplog.pk)

        self.assertEqual(second_response.status_code, HTTPStatus.OK)
        second_token = ServiceToken.objects.get_valid_from_token(
            second_response.json()["token"]
        )
        self.assertNotEqual(second_token.pk, first_token.pk)
        self.assertEqual(
            ServiceToken.objects.filter(
                service_principal=second_token.service_principal,
                created_by=self.user,
            ).count(),
            2,
        )

    def test_creates_a_separate_principal_per_user(self):
        other_project = ProjectFactory()
        other_oplog = OplogFactory(project=other_project)
        ProjectAssignmentFactory(project=other_project, operator=self.other_user)
        _, other_token = APIKey.objects.create_token(
            user=self.other_user,
            name="Other user API token",
        )

        first_response = self.generate_token(
            self.user_token,
            self.oplog.pk,
            service_principal_name="Operation Automation",
        )
        second_response = self.generate_token(
            other_token,
            other_oplog.pk,
            service_principal_name="Operation Automation",
        )

        self.assertEqual(first_response.status_code, HTTPStatus.OK)
        self.assertEqual(second_response.status_code, HTTPStatus.OK)
        principals = ServicePrincipal.objects.filter(
            name="Operation Automation"
        ).order_by("created_by_id")
        self.assertEqual(principals.count(), 2)
        self.assertEqual(
            set(principals.values_list("created_by_id", flat=True)),
            {self.user.pk, self.other_user.pk},
        )


class GraphqlLinkOplogEvidenceTests(TestCase):
    """Collection of tests for :view:`api.GraphqlLinkOplogEvidence`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD, role="user", is_active=True)
        cls.manager = UserFactory(password=PASSWORD, role="manager", is_active=True)
        cls.other_user = UserFactory(password=PASSWORD, role="user", is_active=True)

        cls.project = ProjectFactory()
        cls.report = ReportFactory(project=cls.project)
        cls.assignment = ProjectAssignmentFactory(
            project=cls.project, operator=cls.user
        )

        cls.oplog_entry = OplogEntryFactory(oplog_id__project=cls.project)
        cls.evidence = EvidenceFactory(report=cls.report)

        cls.other_project = ProjectFactory()
        cls.other_report = ReportFactory(project=cls.other_project)
        cls.other_evidence = EvidenceFactory(report=cls.other_report)

        cls.uri = reverse("api:graphql_link_oplog_evidence")

    def setUp(self):
        self.client = Client()
        _, self.user_token = generate_user_jwt(self.user)
        _, self.manager_token = generate_user_jwt(self.manager)
        _, self.other_user_token = generate_user_jwt(self.other_user)

    def _post(self, data, token):
        return self.client.post(
            self.uri,
            json.dumps({"input": data}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

    def test_link_oplog_evidence_success(self):
        """Test that a user with project access can link evidence to an oplog entry."""
        response = self._post(
            {"oplogEntryId": self.oplog_entry.id, "evidenceId": self.evidence.id},
            self.user_token,
        )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertIn("id", result)
        self.oplog_entry.refresh_from_db()
        self.assertIn("evidence", list(self.oplog_entry.tags.names()))

    def test_link_oplog_evidence_idempotent(self):
        """Test that linking the same evidence twice returns the existing link ID."""
        r1 = self._post(
            {"oplogEntryId": self.oplog_entry.id, "evidenceId": self.evidence.id},
            self.user_token,
        )
        r2 = self._post(
            {"oplogEntryId": self.oplog_entry.id, "evidenceId": self.evidence.id},
            self.user_token,
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json()["id"], r2.json()["id"])

    def test_link_oplog_evidence_manager_access(self):
        """Test that a manager can link evidence without a project assignment."""
        response = self._post(
            {"oplogEntryId": self.oplog_entry.id, "evidenceId": self.evidence.id},
            self.manager_token,
        )
        self.assertEqual(response.status_code, 200)

    def test_link_oplog_evidence_without_access(self):
        """Test that a user without project access is rejected."""
        response = self._post(
            {"oplogEntryId": self.oplog_entry.id, "evidenceId": self.evidence.id},
            self.other_user_token,
        )
        self.assertEqual(response.status_code, 401)
        self.assertJSONEqual(
            force_str(response.content),
            {"message": "Unauthorized access", "extensions": {"code": "Unauthorized"}},
        )

    def test_link_oplog_evidence_invalid_entry(self):
        """Test that a non-existent oplog entry returns 400."""
        response = self._post(
            {"oplogEntryId": 99999, "evidenceId": self.evidence.id},
            self.user_token,
        )
        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "message": "Oplog entry does not exist",
                "extensions": {"code": "OplogEntryDoesNotExist"},
            },
        )

    def test_link_oplog_evidence_invalid_evidence(self):
        """Test that a non-existent evidence ID returns 400."""
        response = self._post(
            {"oplogEntryId": self.oplog_entry.id, "evidenceId": 99999},
            self.user_token,
        )
        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "message": "Evidence does not exist",
                "extensions": {"code": "EvidenceDoesNotExist"},
            },
        )

    def test_link_oplog_evidence_project_mismatch(self):
        """Test that evidence from a different project is rejected."""
        response = self._post(
            {"oplogEntryId": self.oplog_entry.id, "evidenceId": self.other_evidence.id},
            self.user_token,
        )
        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "message": "Evidence does not belong to the same project",
                "extensions": {"code": "ProjectMismatch"},
            },
        )

    def test_link_oplog_evidence_no_secret(self):
        """Test that request without action secret is rejected."""
        response = self.client.post(
            self.uri,
            json.dumps(
                {
                    "input": {
                        "oplogEntryId": self.oplog_entry.id,
                        "evidenceId": self.evidence.id,
                    }
                }
            ),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
        )
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)

    def test_link_oplog_evidence_missing_inputs(self):
        """Test that missing required inputs returns 400."""
        response = self.client.post(
            self.uri,
            json.dumps({"input": {}}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )
        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)


class GraphqlUploadOplogRecordingTests(TestCase):
    """Collection of tests for :view:`api.GraphqlUploadOplogRecording`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD, role="user", is_active=True)
        cls.manager = UserFactory(password=PASSWORD, role="manager", is_active=True)
        cls.other_user = UserFactory(password=PASSWORD, role="user", is_active=True)

        cls.project = ProjectFactory()
        cls.assignment = ProjectAssignmentFactory(
            project=cls.project, operator=cls.user
        )
        cls.oplog_entry = OplogEntryFactory(oplog_id__project=cls.project)

        cls.uri = reverse("api:graphql_upload_oplog_recording")

    def setUp(self):
        self.client = Client()
        _, self.user_token = generate_user_jwt(self.user)
        _, self.manager_token = generate_user_jwt(self.manager)
        _, self.other_user_token = generate_user_jwt(self.other_user)

    def _cast_b64(self):
        raw = b'{"version": 2, "width": 80, "height": 24}\n[0.5, "o", "test"]\n'
        return base64.b64encode(raw).decode()

    def _post(self, data, token):
        return self.client.post(
            self.uri,
            json.dumps({"input": data}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

    def test_upload_recording_success(self):
        """Test that a user with project access can upload a recording."""
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": self._cast_b64(),
            "filename": "session.cast",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 201)
        self.assertIn("id", response.json())
        self.oplog_entry.refresh_from_db()
        self.assertIn("recording", list(self.oplog_entry.tags.names()))

    def test_upload_recording_replaces_existing(self):
        """Test that uploading a second recording replaces the first."""
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": self._cast_b64(),
            "filename": "first.cast",
        }
        r1 = self._post(data, self.user_token)
        self.assertEqual(r1.status_code, 201)
        first_id = r1.json()["id"]

        data["filename"] = "second.cast"
        r2 = self._post(data, self.user_token)
        self.assertEqual(r2.status_code, 201)
        second_id = r2.json()["id"]

        # IDs differ — a new recording object was created
        self.assertNotEqual(first_id, second_id)
        # Only one recording exists for the entry
        # Ghostwriter Libraries
        from ghostwriter.oplog.models import OplogEntryRecording

        self.assertEqual(
            OplogEntryRecording.objects.filter(oplog_entry=self.oplog_entry).count(), 1
        )
        # Tag survives the delete-and-replace cycle
        self.oplog_entry.refresh_from_db()
        self.assertIn("recording", list(self.oplog_entry.tags.names()))

    def test_upload_recording_manager_access(self):
        """Test that a manager can upload a recording without a project assignment."""
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": self._cast_b64(),
            "filename": "manager.cast",
        }
        response = self._post(data, self.manager_token)
        self.assertEqual(response.status_code, 201)
        self.oplog_entry.refresh_from_db()
        self.assertIn("recording", list(self.oplog_entry.tags.names()))

    def test_upload_recording_without_access(self):
        """Test that a user without project access is rejected."""
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": self._cast_b64(),
            "filename": "unauth.cast",
        }
        response = self._post(data, self.other_user_token)
        self.assertEqual(response.status_code, 401)
        self.assertJSONEqual(
            force_str(response.content),
            {"message": "Unauthorized access", "extensions": {"code": "Unauthorized"}},
        )

    def test_upload_recording_invalid_entry(self):
        """Test that a non-existent oplog entry returns 400."""
        data = {
            "oplogEntryId": 99999,
            "file_base64": self._cast_b64(),
            "filename": "missing.cast",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "message": "Oplog entry does not exist",
                "extensions": {"code": "OplogEntryDoesNotExist"},
            },
        )

    def test_upload_recording_wrong_extension(self):
        """Test that a non-.cast file extension is rejected."""
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": self._cast_b64(),
            "filename": "session.mp4",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 400)

    def test_upload_recording_cast_gz_accepted(self):
        """Test that .cast.gz files are accepted."""
        # Standard Libraries
        import gzip
        from base64 import b64encode

        cast_content = (
            b'{"version": 2, "width": 80, "height": 24}\n[0.5, "o", "test"]\n'
        )
        gz_content = gzip.compress(cast_content)
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": b64encode(gz_content).decode("utf-8"),
            "filename": "session.cast.gz",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 201)

    def test_upload_recording_invalid_cast_gz_rejected(self):
        """Malformed .cast.gz files are rejected instead of crashing during parsing."""
        # Standard Libraries
        from base64 import b64encode

        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": b64encode(b"\x1f\x8b\x08\x00truncated").decode("utf-8"),
            "filename": "session.cast.gz",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["extensions"]["code"], "Invalid")

    @override_settings(GHOSTWRITER_MAX_FILE_SIZE=128)
    def test_upload_recording_gzip_bomb_like_cast_gz_rejected(self):
        """Compressed recordings that expand beyond the playback safety limit are rejected."""
        # Standard Libraries
        import gzip
        from base64 import b64encode

        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": b64encode(
                gzip.compress(b"a" * (get_cast_decompressed_bytes() + 1))
            ).decode("utf-8"),
            "filename": "session.cast.gz",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["message"], CAST_GZIP_TOO_LARGE_UPLOAD_MESSAGE)

    def test_upload_recording_invalid_base64(self):
        """Test that invalid base64 content is rejected."""
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": "not-valid-base64!!!",
            "filename": "session.cast",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 400)

    def test_upload_recording_oversized_payload_rejected(self):
        """Regression test: payloads exceeding GHOSTWRITER_MAX_FILE_SIZE must return 413, not exhaust memory."""
        oversized_body = b"x" * ((settings.GHOSTWRITER_MAX_FILE_SIZE * 2) + 1)
        response = self.client.post(
            self.uri,
            oversized_body,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["extensions"]["code"], "PayloadTooLarge")

    def test_upload_recording_accepts_valid_file_when_encoded_body_exceeds_file_limit(
        self,
    ):
        """Base64+JSON overhead should not cause a valid sub-limit recording upload to be rejected."""
        cast_bytes = (
            b'{"version": 2, "width": 80, "height": 24}\n'
            + b'[0.5, "o", "'
            + (b"x" * 30)
            + b'"]\n'
        )
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": base64.b64encode(cast_bytes).decode("utf-8"),
            "filename": "session.cast",
        }
        request_body = json.dumps({"input": data}).encode("utf-8")
        max_file_size = (len(cast_bytes) + len(request_body)) // 2

        with override_settings(GHOSTWRITER_MAX_FILE_SIZE=max_file_size):
            self.assertGreater(len(request_body), settings.GHOSTWRITER_MAX_FILE_SIZE)
            self.assertLessEqual(len(cast_bytes), settings.GHOSTWRITER_MAX_FILE_SIZE)

            response = self.client.post(
                self.uri,
                request_body,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
                HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
            )
        self.assertEqual(response.status_code, 201, response.content)

    def test_upload_recording_no_secret(self):
        """Test that request without action secret is rejected."""
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": self._cast_b64(),
            "filename": "session.cast",
        }
        response = self.client.post(
            self.uri,
            json.dumps({"input": data}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
        )
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)

    def test_upload_recording_missing_inputs(self):
        """Test that missing required inputs returns 400."""
        response = self.client.post(
            self.uri,
            json.dumps({"input": {}}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )
        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)

    def test_upload_v2_populates_recording_text(self):
        """An asciicast v2 file extracts 'o' event data into recording_text."""
        # Ghostwriter Libraries
        from ghostwriter.oplog.models import OplogEntryRecording

        raw = b'{"version": 2, "width": 80, "height": 24}\n[0.5, "o", "v2 output"]\n'
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": base64.b64encode(raw).decode(),
            "filename": "v2session.cast",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 201)
        recording = OplogEntryRecording.objects.get(oplog_entry=self.oplog_entry)
        self.assertIn("v2 output", recording.recording_text)

    def test_upload_v3_populates_recording_text(self):
        """An asciicast v3 file extracts both 'o' and 'i' event data into recording_text."""
        # Ghostwriter Libraries
        from ghostwriter.oplog.models import OplogEntryRecording

        raw = (
            b'{"version": 3, "term": {"cols": 80, "rows": 24}}\n'
            b'[0.5, "o", "v3 command output"]\n'
            b'[1.0, "i", "user input"]\n'
        )
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": base64.b64encode(raw).decode(),
            "filename": "v3session.cast",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 201)
        recording = OplogEntryRecording.objects.get(oplog_entry=self.oplog_entry)
        self.assertIn("v3 command output", recording.recording_text)
        self.assertIn("user input", recording.recording_text)

    def test_upload_v1_triggers_warning(self):
        """An asciicast v1 file (unsupported format) uploads successfully but returns a 'warning' key.

        asciicast v1 uses a single JSON object for the entire recording (not newline-delimited
        JSON), so the header will have version=1 and the parser will reject it.
        """
        # v1 format: single JSON object with a 'stdout' array — version key is 1
        raw = b'{"version": 1, "width": 80, "height": 24, "stdout": [[0.5, "hello"]]}\n'
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": base64.b64encode(raw).decode(),
            "filename": "v1session.cast",
        }
        response = self._post(data, self.user_token)
        self.assertEqual(response.status_code, 201)
        result = response.json()
        self.assertIn("warning", result)

    def test_upload_unsupported_version_recording_text_empty(self):
        """When parsing fails the recording still saves, but recording_text is empty."""
        # Ghostwriter Libraries
        from ghostwriter.oplog.models import OplogEntryRecording

        raw = b'{"version": 1, "width": 80, "height": 24, "stdout": [[0.5, "hello"]]}\n'
        data = {
            "oplogEntryId": self.oplog_entry.id,
            "file_base64": base64.b64encode(raw).decode(),
            "filename": "v1empty.cast",
        }
        self._post(data, self.user_token)
        recording = OplogEntryRecording.objects.get(oplog_entry=self.oplog_entry)
        self.assertEqual(recording.recording_text, "")


class GraphqlDownloadRecordingTests(TestCase):
    """Collection of tests for :view:`api.GraphqlDownloadRecording`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD, role="user", is_active=True)
        cls.manager = UserFactory(password=PASSWORD, role="manager", is_active=True)
        cls.other_user = UserFactory(password=PASSWORD, role="user", is_active=True)

        cls.project = ProjectFactory()
        cls.assignment = ProjectAssignmentFactory(
            project=cls.project, operator=cls.user
        )
        cls.oplog_entry = OplogEntryFactory(oplog_id__project=cls.project)
        cls.recording = OplogEntryRecordingFactory(oplog_entry=cls.oplog_entry)

        cls.entry_no_recording = OplogEntryFactory(oplog_id__project=cls.project)

        cls.uri = reverse("api:graphql_download_oplog_recording")

    def setUp(self):
        self.client = Client()
        _, self.user_token = generate_user_jwt(self.user)
        _, self.manager_token = generate_user_jwt(self.manager)
        _, self.other_user_token = generate_user_jwt(self.other_user)

    def _post(self, data, token):
        return self.client.post(
            self.uri,
            json.dumps({"input": data}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )

    def test_download_recording_success(self):
        """Test that a user with project access can download a recording."""
        response = self._post({"oplogEntryId": self.oplog_entry.id}, self.user_token)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["recordingId"], self.recording.id)
        self.assertEqual(result["oplogEntryId"], self.oplog_entry.id)
        self.assertIn("filename", result)
        self.assertIn("downloadUrl", result)
        self.assertIn("fileBase64", result)
        # Verify the base64 decodes to the original file content
        decoded = base64.b64decode(result["fileBase64"])
        self.recording.recording_file.seek(0)
        self.assertEqual(decoded, self.recording.recording_file.read())

    def test_download_recording_with_project_service_token(self):
        """Test that a project-scoped service token can download in-scope recordings."""
        token = create_project_read_service_token(self.user, self.project)
        response = self._post({"oplogEntryId": self.oplog_entry.id}, token)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["recordingId"], self.recording.id)

    def test_download_recording_with_oplog_rw_service_token(self):
        """Test that an oplog-scoped service token can download its oplog's recordings."""
        token = create_oplog_rw_service_token(self.user, self.oplog_entry.oplog_id)
        response = self._post({"oplogEntryId": self.oplog_entry.id}, token)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["recordingId"], self.recording.id)

    def test_download_recording_with_oplog_rw_service_token_rejects_other_oplog(self):
        """Test that an oplog-scoped service token cannot download other oplog recordings."""
        other_entry = OplogEntryFactory()
        OplogEntryRecordingFactory(oplog_entry=other_entry)
        token = create_oplog_rw_service_token(self.user, self.oplog_entry.oplog_id)

        response = self._post({"oplogEntryId": other_entry.id}, token)

        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self.assertJSONEqual(
            force_str(response.content),
            {"message": "Unauthorized access", "extensions": {"code": "Unauthorized"}},
        )

    def test_download_recording_manager_access(self):
        """Test that a manager can download a recording without a project assignment."""
        response = self._post({"oplogEntryId": self.oplog_entry.id}, self.manager_token)
        self.assertEqual(response.status_code, 200)

    def test_download_recording_without_access(self):
        """Test that a user without project access is rejected."""
        response = self._post(
            {"oplogEntryId": self.oplog_entry.id}, self.other_user_token
        )
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
        self.assertJSONEqual(
            force_str(response.content),
            {"message": "Unauthorized access", "extensions": {"code": "Unauthorized"}},
        )

    def test_download_recording_invalid_entry(self):
        """Test that a non-existent oplog entry returns 404."""
        response = self._post({"oplogEntryId": 99999}, self.user_token)
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "message": "Oplog entry not found",
                "extensions": {"code": "OplogEntryNotFound"},
            },
        )

    def test_download_recording_no_recording(self):
        """Test that an oplog entry without a recording returns 404."""
        response = self._post(
            {"oplogEntryId": self.entry_no_recording.id}, self.user_token
        )
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "message": "No recording found for this oplog entry",
                "extensions": {"code": "RecordingNotFound"},
            },
        )

    def test_download_recording_file_not_found(self):
        """Test that a missing physical file returns 404."""
        entry = OplogEntryFactory(oplog_id__project=self.project)
        recording = OplogEntryRecordingFactory(oplog_entry=entry)
        file_path = recording.recording_file.path
        if os.path.exists(file_path):
            os.remove(file_path)

        response = self._post({"oplogEntryId": entry.id}, self.user_token)
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        self.assertJSONEqual(
            force_str(response.content),
            {
                "message": "Recording file not found on server",
                "extensions": {"code": "RecordingFileNotFound"},
            },
        )

    def test_download_recording_no_secret(self):
        """Test that request without action secret is rejected."""
        response = self.client.post(
            self.uri,
            json.dumps({"input": {"oplogEntryId": self.oplog_entry.id}}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
        )
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)

    def test_download_recording_missing_inputs(self):
        """Test that missing required inputs returns 400."""
        response = self.client.post(
            self.uri,
            json.dumps({"input": {}}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.user_token}",
            HTTP_HASURA_ACTION_SECRET=ACTION_SECRET,
        )
        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)

    def test_download_recording_oversized_file_rejected(self):
        """Test that recording files exceeding GHOSTWRITER_MAX_FILE_SIZE are rejected with 413."""
        # Django Imports
        from django.test import override_settings

        # Set the limit to 1 byte so any real file exceeds it
        with override_settings(GHOSTWRITER_MAX_FILE_SIZE=1):
            response = self._post(
                {"oplogEntryId": self.oplog_entry.id}, self.user_token
            )

        self.assertEqual(response.status_code, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        self.assertEqual(response.json()["extensions"]["code"], "FileTooLargeForInline")
