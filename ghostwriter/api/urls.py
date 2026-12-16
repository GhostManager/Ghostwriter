"""This contains all the URL mappings used by the API application."""

# Django Imports
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

# Ghostwriter Libraries
from ghostwriter.api.views import (
    ApiKeyCreate,
    APIKeyDetails,
    ApiKeyExpiryUpdate,
    ApiKeyRegenerate,
    ApiKeyRevoke,
    ServiceTokenCreate,
    ServiceTokenDetails,
    ServiceTokenExpiryUpdate,
    ServiceTokenRegenerate,
    ServiceTokenRevoke,
    GraphqlAttachFinding,
    GraphqlAuthenticationWebhook,
    GraphqlCheckoutDomain,
    GraphqlDomainByName,
    GraphqlSaveDomain,
    GraphqlCheckoutServer,
    GraphqlUserCreate,
    GraphqlDeleteReportTemplateAction,
    GraphqlDomainCheckoutDelete,
    GraphqlDomainUpdateEvent,
    GraphqlDownloadEvidence,
    GraphqlEventTestView,
    GraphqlEvidenceUpdateEvent,
    GraphqlGenerateCodenameAction,
    GraphqlGenerateOplogToken,
    GraphqlGenerateReport,
    GraphqlGetExtraFieldSpecAction,
    GraphqlLoginAction,
    GraphqlOplogEntryCreateEvent,
    GraphqlOplogEntryDeleteEvent,
    GraphqlOplogEntryUpdateEvent,
    GraphqlProjectContactUpdateEvent,
    GraphqlProjectObjectiveUpdateEvent,
    GraphqlProjectSubTaskUpdateEvent,
    GraphqlReportFindingChangeEvent,
    GraphqlReportFindingDeleteEvent,
    GraphqlServerCheckoutDelete,
    GraphqlTestView,
    GraphqlUploadReportTemplateView,
    GraphqlWhoami,
    GraphqlUploadEvidenceView,
    GraphqlLinkOplogEvidence,
    GraphqlUploadOplogRecording,
    GraphqlDownloadRecording,
    CheckEditPermissions,
    CollabTokenRefresh,
    GetTags,
    ObjectsByTag,
    SetTags,
    detect_passive_voice,
)

app_name = "api"

urlpatterns = [
    # Actions
    path("test", csrf_exempt(GraphqlTestView.as_view()), name="graphql_test"),
    path("test_event", csrf_exempt(GraphqlEventTestView.as_view()), name="graphql_event_test"),
    path("webhook", csrf_exempt(GraphqlAuthenticationWebhook.as_view()), name="graphql_webhook"),
    path("login", csrf_exempt(GraphqlLoginAction.as_view()), name="graphql_login"),
    path("whoami", csrf_exempt(GraphqlWhoami.as_view()), name="graphql_whoami"),
    path("createUser", csrf_exempt(GraphqlUserCreate.as_view()), name="graphql_create_user"),
    path(
        "getExtraFieldSpec", csrf_exempt(GraphqlGetExtraFieldSpecAction.as_view()), name="graphql_get_extra_field_spec"
    ),
    path("generateReport", csrf_exempt(GraphqlGenerateReport.as_view()), name="graphql_generate_report"),
    path("checkoutDomain", csrf_exempt(GraphqlCheckoutDomain.as_view()), name="graphql_checkout_domain"),
    path("domainByName", csrf_exempt(GraphqlDomainByName.as_view()), name="graphql_domain_by_name"),
    path("saveDomain", csrf_exempt(GraphqlSaveDomain.as_view()), name="graphql_save_domain"),
    path("checkoutServer", csrf_exempt(GraphqlCheckoutServer.as_view()), name="graphql_checkout_server"),
    path("generateCodename", csrf_exempt(GraphqlGenerateCodenameAction.as_view()), name="graphql_generate_codename"),
    path(
        "generateOplogToken",
        csrf_exempt(GraphqlGenerateOplogToken.as_view()),
        name="graphql_generate_oplog_token",
    ),
    path(
        "deleteDomainCheckout",
        csrf_exempt(GraphqlDomainCheckoutDelete.as_view()),
        name="graphql_domain_checkout_delete",
    ),
    path(
        "deleteServerCheckout",
        csrf_exempt(GraphqlServerCheckoutDelete.as_view()),
        name="graphql_server_checkout_delete",
    ),
    path("deleteTemplate", csrf_exempt(GraphqlDeleteReportTemplateAction.as_view()), name="graphql_delete_template"),
    path("downloadEvidence", csrf_exempt(GraphqlDownloadEvidence.as_view()), name="graphql_download_evidence"),
    path("attachFinding", csrf_exempt(GraphqlAttachFinding.as_view()), name="graphql_attach_finding"),
    path("uploadEvidence", csrf_exempt(GraphqlUploadEvidenceView.as_view()), name="graphql_upload_evidence"),
    path("uploadReportTemplate", csrf_exempt(GraphqlUploadReportTemplateView.as_view()), name="graphql_upload_report_template"),
    path("linkOplogEvidence", csrf_exempt(GraphqlLinkOplogEvidence.as_view()), name="graphql_link_oplog_evidence"),
    path("uploadOplogRecording", csrf_exempt(GraphqlUploadOplogRecording.as_view()), name="graphql_upload_oplog_recording"),
    path("downloadOplogRecording", csrf_exempt(GraphqlDownloadRecording.as_view()), name="graphql_download_oplog_recording"),
    # Events
    path("event/domain/update", csrf_exempt(GraphqlDomainUpdateEvent.as_view()), name="graphql_domain_update_event"),
    path(
        "event/oplogentry/create",
        csrf_exempt(GraphqlOplogEntryCreateEvent.as_view()),
        name="graphql_oplogentry_create_event",
    ),
    path(
        "event/oplogentry/update",
        csrf_exempt(GraphqlOplogEntryUpdateEvent.as_view()),
        name="graphql_oplogentry_update_event",
    ),
    path(
        "event/oplogentry/delete",
        csrf_exempt(GraphqlOplogEntryDeleteEvent.as_view()),
        name="graphql_oplogentry_delete_event",
    ),
    path(
        "event/report/finding/change",
        csrf_exempt(GraphqlReportFindingChangeEvent.as_view()),
        name="graphql_reportfinding_change_event",
    ),
    path(
        "event/report/finding/delete",
        csrf_exempt(GraphqlReportFindingDeleteEvent.as_view()),
        name="graphql_reportfinding_delete_event",
    ),
    path(
        "event/projectcontact/update",
        csrf_exempt(GraphqlProjectContactUpdateEvent.as_view()),
        name="graphql_projectcontact_update_event",
    ),
    path(
        "event/projectobjective/update",
        csrf_exempt(GraphqlProjectObjectiveUpdateEvent.as_view()),
        name="graphql_projectobjective_update_event",
    ),
    path(
        "event/projectsubtask/update",
        csrf_exempt(GraphqlProjectSubTaskUpdateEvent.as_view()),
        name="graphql_projectsubtaske_update_event",
    ),
    path(
        "event/evidence/update",
        csrf_exempt(GraphqlEvidenceUpdateEvent.as_view()),
        name="graphql_evidence_update_event",
    ),
    path("ajax/token/revoke/<int:pk>", ApiKeyRevoke.as_view(), name="ajax_revoke_token"),
    path(
        "ajax/token/details/<int:pk>",
        APIKeyDetails.as_view(),
        name="ajax_token_details",
    ),
    path("token/expiry/<int:pk>", ApiKeyExpiryUpdate.as_view(), name="update_token_expiry"),
    path("token/regenerate/<int:pk>", ApiKeyRegenerate.as_view(), name="regenerate_token"),
    path("token/create", ApiKeyCreate.as_view(), name="ajax_create_token"),
    path(
        "ajax/service-token/details/<int:pk>",
        ServiceTokenDetails.as_view(),
        name="ajax_service_token_details",
    ),
    path("ajax/service-token/revoke/<int:pk>", ServiceTokenRevoke.as_view(), name="ajax_revoke_service_token"),
    path("service-token/expiry/<int:pk>", ServiceTokenExpiryUpdate.as_view(), name="update_service_token_expiry"),
    path("service-token/regenerate/<int:pk>", ServiceTokenRegenerate.as_view(), name="regenerate_service_token"),
    path("service-token/create", ServiceTokenCreate.as_view(), name="ajax_create_service_token"),
    path(
        "check_permissions",
        csrf_exempt(CheckEditPermissions.as_view()),
        name="check_permissions"
    ),
    path(
        "collab/token/refresh",
        CollabTokenRefresh.as_view(),
        name="collab_token_refresh",
    ),
    path("tags/get", csrf_exempt(GetTags.as_view()), name="graphql_get_tags"),
    path("tags/set", csrf_exempt(SetTags.as_view()), name="graphql_set_tags"),
    path("tags/get_by/<str:model>", csrf_exempt(ObjectsByTag.as_view()), name="graphql_objects_by_tag"),
    # Passive Voice Detection
    path("v1/passive-voice/detect", detect_passive_voice, name="passive_voice_detect"),
]
