"""Session authentication for long-lived Django Channels connections."""

# Standard Libraries
import json
from importlib import import_module
from types import SimpleNamespace
from typing import NoReturn

# Django Imports
from django.conf import settings
from django.contrib.auth import get_user

# 3rd Party Libraries
from allauth.mfa.utils import is_mfa_enabled
from channels.db import database_sync_to_async
from channels.exceptions import StopConsumer
from channels.generic.websocket import AsyncWebsocketConsumer


def socket_user_allowed(user):
    """Match the HTTP account activity and MFA enrollment requirements."""
    return user.is_authenticated and user.is_active and (not user.require_mfa or is_mfa_enabled(user))


@database_sync_to_async
def current_socket_user(scope):
    """Resolve the original session again so logout, expiry and role changes take effect."""
    session_store = import_module(settings.SESSION_ENGINE).SessionStore
    request = SimpleNamespace(session=session_store(session_key=scope["session"].session_key))
    user = get_user(request)
    if user.is_active and user.pk == scope["user"].pk:
        return user
    return None


async def deny_socket_connection(consumer) -> NoReturn:
    """Send a browser-visible denial and raise StopConsumer before joining any group."""
    # Closing before accept rejects the HTTP upgrade and hides 4403 from the client.
    await consumer.accept()
    await consumer.close(code=4403)
    raise StopConsumer()


class NotificationConsumer(AsyncWebsocketConsumer):
    """Reauthorize server notifications until this connection starts closing."""

    closing = False

    async def deliver_notification(self, event, can_access, resource_id):
        if self.closing:
            return
        user = await current_socket_user(self.scope)
        if user is not None and await can_access(resource_id, user):
            await self.send(text_data=json.dumps({"message": event["message"]}))
            return

        # Ignore queued events until disconnect. A rotated cookie can retry once
        # with its new session, while an explicit permission denial ends retries.
        self.closing = True
        await self.close(code=1012 if user is None else 4403)
