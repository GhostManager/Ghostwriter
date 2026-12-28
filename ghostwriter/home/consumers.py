"""This contains all the WebSocket consumers used by the Home application."""

# 3rd Party Libraries
from channels.db import database_sync_to_async

# Ghostwriter Libraries
from ghostwriter.modules.websocket import (
    NotificationConsumer,
    deny_socket_connection,
    socket_user_allowed,
)


def user_can_access_channel(username, user):
    """Return whether a user can connect to the requested notification channel."""
    if not socket_user_allowed(user):
        return False
    if username == "all":
        return True
    return username == user.get_clean_username()


user_can_access_channel_async = database_sync_to_async(user_can_access_channel)


class UserConsumer(NotificationConsumer):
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
            return await deny_socket_connection(self)

        self.user_group_name = "notify_%s" % self.username
        await self.channel_layer.group_add(self.user_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if self.user_group_name:
            await self.channel_layer.group_discard(self.user_group_name, self.channel_name)

    async def message(self, event):
        await self.deliver_notification(event, user_can_access_channel_async, self.username)
