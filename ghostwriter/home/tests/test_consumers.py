# Standard Libraries
import json
import logging
from asgiref.testing import ApplicationCommunicator
from unittest.mock import AsyncMock, patch

# Django Imports
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.test import AsyncClient, TransactionTestCase, override_settings

# 3rd Party Libraries
from channels.auth import AuthMiddlewareStack
from channels.layers import InMemoryChannelLayer, get_channel_layer
from channels.routing import URLRouter

# Ghostwriter Libraries
from ghostwriter.factories import UserFactory
from ghostwriter.home.consumers import user_can_access_channel
from ghostwriter.home.routing import websocket_urlpatterns

logging.disable(logging.CRITICAL)

PASSWORD = "SuperNaturalReporting!"


class UserConsumerAccessTests(TransactionTestCase):
    """Tests for user notification WebSocket access decisions."""

    def setUp(self):
        self.user = UserFactory(password=PASSWORD)
        self.other_user = UserFactory(password=PASSWORD)
        self.inactive_user = UserFactory(password=PASSWORD, is_active=False)

    def test_user_can_access_own_notification_channel(self):
        self.assertTrue(
            user_can_access_channel(self.user.get_clean_username(), self.user)
        )

    def test_user_cannot_access_another_users_notification_channel(self):
        self.assertFalse(
            user_can_access_channel(self.other_user.get_clean_username(), self.user)
        )

    def test_active_user_can_access_all_notification_channel(self):
        self.assertTrue(user_can_access_channel("all", self.user))

    def test_inactive_user_cannot_access_notification_channel(self):
        self.assertFalse(
            user_can_access_channel(
                self.inactive_user.get_clean_username(), self.inactive_user
            )
        )

    @override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
    async def test_denied_user_handshakes_never_join_group(self):
        self.other_user.require_mfa = True
        cases = (
            (AnonymousUser(), "all"),
            (self.user, self.other_user.get_clean_username()),
            (self.other_user, "all"),
        )
        for user, channel in cases:
            with self.subTest(user=user.pk, channel=channel), patch.object(
                InMemoryChannelLayer, "group_add", new_callable=AsyncMock
            ) as join:
                socket = ApplicationCommunicator(
                    URLRouter(websocket_urlpatterns),
                    {"type": "websocket", "path": f"/ws/users/{channel}/", "user": user},
                )
                await socket.send_input({"type": "websocket.connect"})
                self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
                self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 4403})
                await socket.wait()
                join.assert_not_awaited()

    @override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
    async def test_long_username_receives_personal_notification(self):
        self.user.username = "é" * 47
        await self.user.asave()
        await self.async_client.aforce_login(self.user)
        session = await self.async_client.asession()
        key = self.user.get_clean_username()
        cookie = f"{settings.SESSION_COOKIE_NAME}={session.session_key}".encode()
        socket = ApplicationCommunicator(AuthMiddlewareStack(URLRouter(websocket_urlpatterns)), {
            "type": "websocket", "path": f"/ws/users/{key}/", "headers": [(b"cookie", cookie)],
        })
        await socket.send_input({"type": "websocket.connect"})
        self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
        await get_channel_layer().group_send(f"notify_{key}", {"type": "message", "message": "personal"})
        self.assertEqual(json.loads((await socket.receive_output())["text"]), {"message": "personal"})
        await socket.send_input({"type": "websocket.disconnect", "code": 1000})
        await socket.wait()

    @override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
    async def test_notifications_are_server_only_and_stop_after_logout(self):
        async def subscribe(client, user):
            await client.aforce_login(user)
            session = await client.asession()
            cookie = f"{settings.SESSION_COOKIE_NAME}={session.session_key}".encode()
            socket = ApplicationCommunicator(
                AuthMiddlewareStack(URLRouter(websocket_urlpatterns)),
                {"type": "websocket", "path": "/ws/users/all/", "headers": [(b"cookie", cookie)]},
            )
            await socket.send_input({"type": "websocket.connect"})
            self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
            return socket

        sender = await subscribe(AsyncClient(), self.user)
        listener = await subscribe(self.async_client, self.other_user)
        await sender.send_input({"type": "websocket.receive", "text": '{"message":"forged"}'})
        await sender.send_input({"type": "websocket.disconnect", "code": 1000})
        await sender.wait()
        layer = get_channel_layer()
        await layer.group_send("notify_all", {"type": "message", "message": "authorized"})
        result = await listener.receive_output()
        self.assertEqual(json.loads(result["text"]), {"message": "authorized"})
        await self.async_client.alogout()
        await layer.group_send("notify_all", {"type": "message", "message": "private"})
        self.assertEqual(await listener.receive_output(), {"type": "websocket.close", "code": 1012})
        await listener.send_input({"type": "websocket.disconnect", "code": 1000})
        await listener.wait()
