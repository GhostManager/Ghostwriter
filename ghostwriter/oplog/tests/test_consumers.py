# Standard Libraries
import json
import logging
from asgiref.sync import async_to_sync
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

# Django Imports
from django.test import TransactionTestCase

# Ghostwriter Libraries
from ghostwriter.factories import (
    OplogEntryFactory,
    OplogFactory,
    ProjectAssignmentFactory,
    UserFactory,
)
from ghostwriter.oplog.consumers import (
    OplogEntryConsumer,
    copy_oplog_entry,
    create_oplog_entry,
    user_can_access_oplog,
)
from ghostwriter.oplog.models import OplogEntry
from ghostwriter.rolodex.models import ProjectAssignment

logging.disable(logging.CRITICAL)

PASSWORD = "SuperNaturalReporting!"


class OplogConsumerAccessTests(TransactionTestCase):
    """Tests for oplog WebSocket access decisions."""

    def setUp(self):
        self.oplog = OplogFactory()
        self.user = UserFactory(password=PASSWORD)
        self.other_user = UserFactory(password=PASSWORD)
        self.inactive_user = UserFactory(password=PASSWORD, is_active=False)
        ProjectAssignmentFactory(project=self.oplog.project, operator=self.user)

    def test_assigned_user_can_access_oplog_socket(self):
        self.assertTrue(user_can_access_oplog(self.oplog.id, self.user))

    def test_unassigned_user_cannot_access_oplog_socket(self):
        self.assertFalse(user_can_access_oplog(self.oplog.id, self.other_user))

    def test_inactive_user_cannot_access_oplog_socket(self):
        self.assertFalse(user_can_access_oplog(self.oplog.id, self.inactive_user))

    def test_missing_oplog_denies_socket_access(self):
        self.assertFalse(user_can_access_oplog(0, self.user))

    def authenticated_consumer(self):
        self.client.force_login(self.user)
        consumer = OplogEntryConsumer()
        consumer.scope = {
            "user": self.user,
            "session": self.client.session,
            "url_route": {"kwargs": {"pk": self.oplog.pk}},
        }
        consumer.send = AsyncMock()
        return consumer

    def test_cursor_survives_a_moved_null_date_boundary(self):
        # PostgreSQL places all 101 NULL dates before the dated row.
        rows = OplogEntry.objects.bulk_create([OplogEntry(oplog_id=self.oplog) for _ in range(101)])
        dated = OplogEntryFactory(oplog_id=self.oplog)
        consumer = self.authenticated_consumer()

        def sync(offset):
            async_to_sync(consumer.receive)(json.dumps({
                "action": "sync", "oplog_id": self.oplog.pk, "offset": offset, "use_cursor": True,
            }))
            return [row["id"] for row in json.loads(consumer.send.await_args.kwargs["text_data"])["data"]]

        first = sync(0)
        self.assertEqual(first, [row.pk for row in reversed(rows[1:])])
        OplogEntry.objects.filter(pk=first[-1]).update(start_date=dated.start_date)
        second = sync(100)
        self.assertEqual(second, [rows[0].pk, dated.pk, first[-1]])
        self.assertEqual(sync(103), [])

    def test_continuation_uses_the_boundary_returned_with_its_request(self):
        rows = OplogEntry.objects.bulk_create([OplogEntry(oplog_id=self.oplog) for _ in range(102)])
        consumer = self.authenticated_consumer()

        def sync(request_id, offset=0, cursor=None):
            async_to_sync(consumer.receive)(json.dumps({
                "action": "sync", "oplog_id": self.oplog.pk, "request_id": request_id,
                "offset": offset, "cursor": cursor,
            }))
            response = json.loads(consumer.send.await_args.kwargs["text_data"])
            self.assertEqual(response["request_id"], request_id)
            return response

        first = sync(1)
        rows[-1].delete()
        newer = sync(2)
        self.assertNotEqual(first["next_cursor"], newer["next_cursor"])
        continued = sync(3, 100, first["next_cursor"])
        self.assertEqual([row["id"] for row in continued["data"]], [rows[1].pk, rows[0].pk])

    def test_whitespace_only_sync_returns_all_entries_and_keeps_socket_usable(self):
        entry = OplogEntryFactory(oplog_id=self.oplog)
        consumer = self.authenticated_consumer()
        consumer.close = AsyncMock()
        for search in (" ", "\t  ", ""):
            with self.subTest(search=search):
                async_to_sync(consumer.receive)(json.dumps({
                    "action": "sync", "oplog_id": self.oplog.pk, "offset": 0, "filter": search,
                }))
                response = json.loads(consumer.send.await_args.kwargs["text_data"])
                self.assertEqual(response["filter"], search)
                self.assertEqual([row["id"] for row in response["data"]], [entry.pk])
        async_to_sync(consumer.receive)(json.dumps({"action": "fetch_entry", "oplogEntryId": entry.pk}))
        response = json.loads(consumer.send.await_args.kwargs["text_data"])
        self.assertEqual(response["action"], "fetch_entry")
        self.assertEqual(response["data"]["id"], entry.pk)
        consumer.close.assert_not_awaited()

    @patch(
        "ghostwriter.oplog.consumers.create_oplog_entry",
        new_callable=AsyncMock,
    )
    def test_create_returns_modal_request_scoped_acknowledgement(self, mock_create):
        mock_create.return_value = 42
        consumer = self.authenticated_consumer()

        async_to_sync(consumer.receive)(
            text_data=json.dumps(
                {
                    "action": "create",
                    "oplog_id": self.oplog.id,
                    "modal_request_id": "request-123",
                }
            )
        )

        mock_create.assert_awaited_once_with(self.oplog.id, self.user)
        consumer.send.assert_awaited_once()
        response = json.loads(consumer.send.await_args.kwargs["text_data"])
        self.assertEqual(
            response,
            {
                "action": "create_modal_ack",
                "modal_request_id": "request-123",
                "entry_id": 42,
            },
        )

    @patch(
        "ghostwriter.oplog.consumers.create_oplog_entry",
        new_callable=AsyncMock,
    )
    def test_create_failure_returns_empty_acknowledgement(self, mock_create):
        mock_create.return_value = None
        consumer = self.authenticated_consumer()

        async_to_sync(consumer.receive)(
            text_data=json.dumps(
                {
                    "action": "create",
                    "oplog_id": self.oplog.id,
                    "modal_request_id": "request-456",
                }
            )
        )

        response = json.loads(consumer.send.await_args.kwargs["text_data"])
        self.assertEqual(response["action"], "create_modal_ack")
        self.assertEqual(response["modal_request_id"], "request-456")
        self.assertIsNone(response["entry_id"])

    @patch(
        "ghostwriter.oplog.consumers.create_oplog_entry",
        new_callable=AsyncMock,
    )
    def test_create_without_modal_request_sends_no_acknowledgement(self, mock_create):
        mock_create.return_value = 42
        consumer = self.authenticated_consumer()

        async_to_sync(consumer.receive)(
            text_data=json.dumps(
                {
                    "action": "create",
                    "oplog_id": self.oplog.id,
                }
            )
        )

        mock_create.assert_awaited_once_with(self.oplog.id, self.user)
        consumer.send.assert_not_awaited()


    def test_disabled_assigned_user_loses_reads_and_writes(self):
        entry = OplogEntryFactory(oplog_id=self.oplog)
        consumer = self.authenticated_consumer()
        consumer.close = AsyncMock()
        type(self.user).objects.filter(pk=self.user.pk).update(is_active=False)
        async_to_sync(consumer.receive)(json.dumps({"action": "delete", "oplogEntryId": entry.pk}))
        async_to_sync(consumer.send_oplog_entry)({"text": "private"})
        self.assertTrue(OplogEntry.objects.filter(pk=entry.pk).exists())
        consumer.send.assert_not_awaited()
        consumer.close.assert_awaited_once_with(code=1012)

    def test_cross_project_entry_and_revoked_manager_socket(self):
        other_entry = OplogEntryFactory()
        self.user.role = "manager"
        self.user.save()
        consumer = self.authenticated_consumer()
        consumer.close = AsyncMock()
        for action in ("delete", "copy", "fetch_entry"):
            async_to_sync(consumer.receive)(json.dumps({"action": action, "oplogEntryId": other_entry.pk}))
        self.assertEqual(OplogEntry.objects.filter(oplog_id=other_entry.oplog_id).count(), 1)
        self.assertTrue(OplogEntry.objects.filter(pk=other_entry.pk).exists())
        consumer.send.assert_awaited_once()
        self.assertEqual(json.loads(consumer.send.await_args.kwargs["text_data"]),
                         {"action": "entry_unavailable", "oplogEntryId": other_entry.pk})
        local_entry = OplogEntryFactory(oplog_id=self.oplog)
        for action in ("create", "sync"):
            with self.subTest(action=action):
                consumer = self.authenticated_consumer()
                consumer.close = AsyncMock()
                async_to_sync(consumer.receive)(json.dumps({"action": action, "oplog_id": other_entry.oplog_id_id}))
                async_to_sync(consumer.receive)(json.dumps({"action": "delete", "oplogEntryId": local_entry.pk}))
                async_to_sync(consumer.send_oplog_entry)({"text": "queued"})
                consumer.close.assert_awaited_once_with(code=4403)
                consumer.send.assert_not_awaited()
                self.assertTrue(OplogEntry.objects.filter(pk=local_entry.pk).exists())
                self.assertEqual(OplogEntry.objects.filter(oplog_id=other_entry.oplog_id).count(), 1)
        consumer = self.authenticated_consumer()
        consumer.close = AsyncMock()
        ProjectAssignment.objects.filter(project=self.oplog.project, operator=self.user).delete()
        type(self.user).objects.filter(pk=self.user.pk).update(role="user")
        async_to_sync(consumer.receive)(json.dumps({"action": "delete", "oplogEntryId": other_entry.pk}))
        async_to_sync(consumer.send_oplog_entry)({"text": "revoked"})
        consumer.close.assert_awaited_once_with(code=4403)
        consumer.send.assert_not_awaited()
        self.assertTrue(OplogEntry.objects.filter(pk=other_entry.pk).exists())


class OplogConsumerCreateTests(TransactionTestCase):
    """Tests for creating entries from the asynchronous consumer."""

    def setUp(self):
        self.oplog = OplogFactory()
        self.user = UserFactory(password=PASSWORD)
        self.other_user = UserFactory(password=PASSWORD)
        ProjectAssignmentFactory(project=self.oplog.project, operator=self.user)

    def test_create_returns_entry_id(self):
        entry_id = async_to_sync(create_oplog_entry)(self.oplog.id, self.user)

        entry = OplogEntry.objects.get(id=entry_id)
        self.assertEqual(entry.oplog_id_id, self.oplog.id)
        self.assertEqual(entry.operator_name, self.user.username)

    def test_create_without_edit_access_returns_none(self):
        entry_id = async_to_sync(create_oplog_entry)(
            self.oplog.id,
            self.other_user,
        )

        self.assertIsNone(entry_id)
        self.assertFalse(
            OplogEntry.objects.filter(
                oplog_id=self.oplog,
                operator_name=self.other_user.username,
            ).exists()
        )

    @patch("ghostwriter.oplog.consumers.timezone.now")
    def test_copy_uses_current_instant(self, mock_now):
        expected_now = datetime(2026, 1, 15, 20, 30, 45, tzinfo=timezone.utc)
        mock_now.return_value = expected_now
        entry = OplogEntryFactory(oplog_id=self.oplog)

        async_to_sync(copy_oplog_entry)(entry.id, self.user, self.oplog.pk)

        copied_entry = OplogEntry.objects.filter(oplog_id=self.oplog).exclude(id=entry.id).get()
        self.assertEqual(copied_entry.start_date, expected_now)
        self.assertEqual(copied_entry.end_date, expected_now)
