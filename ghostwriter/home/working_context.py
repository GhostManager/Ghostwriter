"""Helpers for a user's working report and pinned workspace objects."""

# Standard Libraries
from collections import OrderedDict

# Django Imports
from django.contrib.auth import get_user_model
from django.db import transaction
from django.urls import reverse

# Ghostwriter Libraries
from ghostwriter.reporting.models import Report
from ghostwriter.rolodex.models import Client, Project

WORKSPACE_PREFERENCES_VERSION = 1
PINNABLE_WORK_TYPES = ("client", "project", "report")
RECENT_REPORT_LIMIT = 6


def _positive_id(value):
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value > 0 else None


def normalize_workspace_preferences(preferences):
    """Return a safe, versioned workspace preference payload."""
    if (
        not isinstance(preferences, dict)
        or preferences.get("version") != WORKSPACE_PREFERENCES_VERSION
    ):
        preferences = {}

    pinned = []
    seen = set()
    raw_pinned = preferences.get("pinned", ())
    if not isinstance(raw_pinned, (list, tuple)):
        raw_pinned = ()
    for item in raw_pinned:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        try:
            object_id = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        key = (item_type, object_id)
        if item_type not in PINNABLE_WORK_TYPES or object_id < 1 or key in seen:
            continue
        pinned.append({"type": item_type, "id": object_id})
        seen.add(key)

    recent_reports = []
    raw_recent = preferences.get("recent_reports", ())
    if not isinstance(raw_recent, (list, tuple)):
        raw_recent = ()
    for report_id in raw_recent:
        try:
            report_id = int(report_id)
        except (TypeError, ValueError):
            continue
        if report_id > 0 and report_id not in recent_reports:
            recent_reports.append(report_id)
        if len(recent_reports) == RECENT_REPORT_LIMIT:
            break

    normalized = {
        "version": WORKSPACE_PREFERENCES_VERSION,
        "pinned": pinned,
        "recent_reports": recent_reports,
    }
    if "working_report_id" in preferences:
        normalized["working_report_id"] = _positive_id(preferences["working_report_id"])
    return normalized


def get_workspace_preferences(user):
    """Return normalized workspace preferences for ``user``."""
    return normalize_workspace_preferences(getattr(user, "workspace_preferences", {}))


def save_workspace_preferences(user, preferences):
    """Normalize and persist workspace preferences for ``user``."""
    normalized = normalize_workspace_preferences(preferences)
    user.workspace_preferences = normalized
    user.save(update_fields=["workspace_preferences"])
    return normalized


def _working_report_id(request, preferences):
    if "working_report_id" in preferences:
        return preferences["working_report_id"]

    # Existing sessions and recent selections predate the explicit preference.
    legacy_report = request.session.get("active_report")
    if isinstance(legacy_report, dict) and "id" in legacy_report:
        return _positive_id(legacy_report["id"])
    return next(iter(preferences["recent_reports"]), None)


def get_working_report_id(request):
    """Return the selected ID. Callers that use it must check report access."""
    if not request.user.is_authenticated:
        return None
    preferences = get_workspace_preferences(request.user)
    report_id = _working_report_id(request, preferences)
    legacy = request.session.get("active_report")
    if report_id and "working_report_id" not in preferences and isinstance(legacy, dict) and "id" in legacy:
        return _promote_legacy_selection(request.user, report_id)
    return report_id


@transaction.atomic
def _promote_legacy_selection(user, report_id):
    preferences = _locked_workspace_preferences(user)
    if "working_report_id" in preferences:
        return preferences["working_report_id"]
    report = Report.objects.select_related("project").filter(pk=report_id).first()
    if report and report.user_can_edit(user):
        preferences["working_report_id"] = report_id
        save_workspace_preferences(user, preferences)
    return report_id


def get_working_report(request):
    """Resolve the selection to an editable report once per request."""
    if not hasattr(request, "_working_report"):
        report = None
        report_id = get_working_report_id(request)
        if report_id is not None:
            report = (
                Report.objects.select_related("project", "project__client", "project__project_type")
                .filter(pk=report_id)
                .first()
            )
        request._working_report = report if report and report.user_can_edit(request.user) else None
    return request._working_report


def _locked_workspace_preferences(user):
    locked_user = get_user_model().objects.select_for_update().only("workspace_preferences").get(pk=user.pk)
    return get_workspace_preferences(locked_user)


@transaction.atomic
def set_working_report(user, report_id):
    """Save the selected report and record it in the user's recent report history."""
    preferences = _locked_workspace_preferences(user)
    preferences["working_report_id"] = report_id
    recent_reports = [
        item for item in preferences["recent_reports"] if item != report_id
    ]
    preferences["recent_reports"] = [report_id, *recent_reports][
        :RECENT_REPORT_LIMIT
    ]
    save_workspace_preferences(user, preferences)


@transaction.atomic
def clear_working_report(request, report_id):
    """Clear a deleted selection while preserving any newer selection."""
    preferences = _locked_workspace_preferences(request.user)
    if _working_report_id(request, preferences) == report_id:
        preferences["working_report_id"] = None
        save_workspace_preferences(request.user, preferences)


@transaction.atomic
def toggle_pinned_work(user, item_type, object_id):
    """Toggle a permission-checked work object in the user's pinned list."""
    preferences = _locked_workspace_preferences(user)
    key = {"type": item_type, "id": int(object_id)}
    is_pinned = key in preferences["pinned"]
    if is_pinned:
        preferences["pinned"].remove(key)
    else:
        preferences["pinned"].append(key)
    save_workspace_preferences(user, preferences)
    return not is_pinned


def _serialize_client(client):
    return {
        "type": "client",
        "id": client.id,
        "label": client.name,
        "meta": "Client",
        "url": client.get_absolute_url(),
        "icon": "fas fa-building",
    }


def _serialize_project(project):
    return {
        "type": "project",
        "id": project.id,
        "label": str(project),
        "meta": project.client.name,
        "url": project.get_absolute_url(),
        "icon": "fas fa-project-diagram",
    }


def _serialize_report(report, active_report_id=None):
    return {
        "type": "report",
        "id": report.id,
        "label": report.title,
        "meta": str(report.project),
        "url": report.get_absolute_url(),
        "icon": "fas fa-file-alt",
        "working": report.id == active_report_id,
        "activate_url": reverse(
            "reporting:ajax_activate_report", kwargs={"pk": report.id}
        ),
    }


def get_pinned_work(user, active_report_id=None):
    """Return visible pinned work in the user's chosen order."""
    preferences = get_workspace_preferences(user)
    pinned = preferences["pinned"]
    ids_by_type = {
        item_type: [item["id"] for item in pinned if item["type"] == item_type]
        for item_type in PINNABLE_WORK_TYPES
    }

    clients = {
        client.id: client
        for client in Client.for_user(user).filter(id__in=ids_by_type["client"])
    }
    projects = {
        project.id: project
        for project in Project.user_viewable(user)
        .select_related("client", "project_type")
        .filter(id__in=ids_by_type["project"])
    }
    reports = {
        report.id: report
        for report in Report.user_viewable(user)
        .select_related("project", "project__client", "project__project_type")
        .filter(id__in=ids_by_type["report"])
    }

    serialized = []
    for item in pinned:
        obj = {
            "client": clients,
            "project": projects,
            "report": reports,
        }[
            item["type"]
        ].get(item["id"])
        if obj is None:
            continue
        serializer = {
            "client": _serialize_client,
            "project": _serialize_project,
            "report": lambda report: _serialize_report(report, active_report_id),
        }[item["type"]]
        serialized.append(serializer(obj))
    return serialized


def build_working_context_catalog(user, active_report_id=None):
    """Return report choices grouped by client and project for the switcher."""
    preferences = get_workspace_preferences(user)
    pinned_keys = {(item["type"], item["id"]) for item in preferences["pinned"]}
    recent_positions = {
        report_id: index
        for index, report_id in enumerate(preferences["recent_reports"])
    }

    reports = list(
        Report.objects.filter(project__in=Project.user_editable(user))
        .select_related("project", "project__client", "project__project_type")
        .filter(archived=False)
    )
    reports.sort(
        key=lambda report: (
            report.id != active_report_id,
            ("report", report.id) not in pinned_keys,
            recent_positions.get(report.id, RECENT_REPORT_LIMIT + 1),
            report.complete,
            report.project.end_date,
            report.project.client.name.lower(),
            report.title.lower(),
        )
    )

    grouped_projects = OrderedDict()
    for report in reports:
        project = report.project
        client = project.client
        group = grouped_projects.setdefault(
            project.id,
            {
                "client": {
                    **_serialize_client(client),
                    "pinned": ("client", client.id) in pinned_keys,
                },
                "project": {
                    **_serialize_project(project),
                    "pinned": ("project", project.id) in pinned_keys,
                    "complete": project.complete,
                },
                "reports": [],
            },
        )
        group["reports"].append(
            {
                **_serialize_report(report, active_report_id),
                "pinned": ("report", report.id) in pinned_keys,
                "complete": report.complete,
                "delivered": report.delivered,
                "recent": report.id in recent_positions,
            }
        )

    return {
        "active_report_id": active_report_id,
        "groups": list(grouped_projects.values()),
        "pinned_items": get_pinned_work(user, active_report_id),
    }
