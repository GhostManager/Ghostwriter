# Django Imports
from django.conf import settings
from django.utils.crypto import salted_hmac

# Ghostwriter Libraries
from ghostwriter.home.editor_shortcuts import get_editor_shortcuts_date_config
from ghostwriter.home.navigation import get_sidebar_navigation
from ghostwriter.home.working_context import get_pinned_work, get_working_report
from ghostwriter.oplog.models import Oplog


def get_active_engagement(request):
    """Return the user's working report and its engagement context."""
    report = get_working_report(request)
    if not report:
        return None

    activity_logs = (
        Oplog.user_viewable(request.user)
        .filter(project=report.project)
        .order_by("name", "pk")
    )

    return {
        "report": report,
        "project": report.project,
        "client": report.project.client,
        "activity_logs": activity_logs,
    }


def selected_settings(request):
    active_engagement = get_active_engagement(request)
    active_report_id = (
        active_engagement["report"].id if active_engagement else None
    )
    session_key = request.session.session_key if request.user.is_authenticated else None
    return {
        "VERSION": settings.VERSION,
        "RELEASE_DATE": settings.RELEASE_DATE,
        "active_engagement": active_engagement,
        "working_report_channel": (
            salted_hmac("ghostwriter.working-report", session_key).hexdigest() if session_key else ""
        ),
        "pinned_work": (
            get_pinned_work(request.user, active_report_id)
            if request.user.is_authenticated
            else []
        ),
        "sidebar_navigation": get_sidebar_navigation(request),
        "EDITOR_SHORTCUTS_DATE_CONFIG": (
            get_editor_shortcuts_date_config()
            if request.user.is_authenticated
            else None
        ),
    }
