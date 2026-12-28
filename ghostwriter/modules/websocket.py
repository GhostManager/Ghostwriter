"""Session authentication for long-lived Django Channels connections."""

from importlib import import_module
from types import SimpleNamespace

from channels.db import database_sync_to_async
from django.conf import settings
from django.contrib.auth import get_user


@database_sync_to_async
def current_socket_user(scope):
    """Resolve the original session again so logout, expiry and role changes take effect."""
    session_store = import_module(settings.SESSION_ENGINE).SessionStore
    request = SimpleNamespace(session=session_store(session_key=scope["session"].session_key))
    user = get_user(request)
    if user.is_active and user.pk == scope["user"].pk:
        return user
    return None
