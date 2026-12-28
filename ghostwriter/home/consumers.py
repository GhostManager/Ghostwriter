"""This contains all the WebSocket consumers used by the Home application."""

# Standard Libraries
import json

# 3rd Party Libraries
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from ghostwriter.modules.websocket import current_socket_user, deny_socket_connection, socket_user_allowed


def user_can_access_channel(username, user):
    """Return whether a user can connect to the requested notification channel."""
    if not socket_user_allowed(user):
        return False
    if username == "all":
        return True
    return username == user.get_clean_username()


user_can_access_channel_async = database_sync_to_async(user_can_access_channel)


class UserConsumer(AsyncWebsocketConsumer):
    """Handle notifications related individual :model:`users.User` over WebSockets."""

    def __init__(self):
        super().__init__()
        self.user = None
        self.username = None
        self.user_group_name = None

    async def connect(self):
        self.user = self.scope["user"]
        self.username = self.scope["url_route"]["kwargs"]["username"]
        if not await user_can_access_channel_async(self.username, self.user):
            await deny_socket_connection(self)

        self.user_group_name = "notify_%s" % self.username
        await self.channel_layer.group_add(self.user_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if self.user_group_name:
            await self.channel_layer.group_discard(self.user_group_name, self.channel_name)

    async def message(self, event):
        user = await current_socket_user(self.scope)
        if user is None:
            await self.close(code=1012)
            return
        if not await user_can_access_channel_async(self.username, user):
            await self.close(code=4403)
            return
        message = event["message"]
        await self.send(text_data=json.dumps({"message": message}))
