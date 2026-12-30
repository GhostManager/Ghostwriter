"""Exercise entry/child lock ordering using two PostgreSQL sessions."""

import base64
import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import Queue
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import AsyncMock, patch

from django.contrib import admin
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.test import RequestFactory, TransactionTestCase
from django.utils import timezone

from ghostwriter.api.views import GraphqlUploadOplogRecording
from ghostwriter.factories import MgrFactory, OplogEntryFactory, OplogEntryRecordingFactory
from ghostwriter.oplog.admin import OplogEntryAdmin
from ghostwriter.oplog.models import OplogEntry, OplogEntryClearedDate, OplogEntryRecording
from ghostwriter.oplog.views import OplogEntryDelete, OplogRecordingUpload, OplogSanitize


class OplogLockOrderTests(TransactionTestCase):
    def setUp(self):
        self.entry = OplogEntryFactory()
        self.manager = MgrFactory()
        self.requests = RequestFactory()

    @contextmanager
    def while_competitor_waits_for_entry(self, operation):
        """Hold the entry until PostgreSQL confirms the other session is blocked on us."""
        pid = Queue()

        def compete():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid.put(cursor.fetchone()[0])
                return operation()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                OplogEntry.objects.select_for_update().get(pk=self.entry.pk)
                future = pool.submit(compete)
                other_pid = pid.get(timeout=10)
                with connection.cursor() as cursor:
                    deadline = monotonic() + 10
                    while monotonic() < deadline:
                        cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [other_pid])
                        if cursor.fetchone()[0]:
                            break
                        if future.done():
                            self.fail(f"Competing operation finished before blocking: {future.result()}")
                        sleep(0.01)
                    else:
                        self.fail("Competing operation did not wait for the entry lock")
                yield
            future.result(timeout=10)

    def test_deletion_waits_for_restoration_before_removing_marker(self):
        entry_id = self.entry.pk
        rows = OplogEntry.objects.filter(pk=entry_id)
        rows.update(start_date=None)
        marker = OplogEntryClearedDate.objects.create(entry_id=entry_id, field="start_date")

        with self.while_competitor_waits_for_entry(lambda: rows.get().delete()):
            # Fail immediately if the waiting deleter already locked the child.
            OplogEntryClearedDate.objects.select_for_update(nowait=True).get(pk=marker.pk)
            rows.update(start_date=timezone.now())
            self.assertFalse(OplogEntryClearedDate.objects.filter(pk=marker.pk).exists())
        self.assertFalse(rows.exists())

    def test_recording_replacement_waits_for_sanitization_before_locking_recording(self):
        def replace():
            cast = SimpleUploadedFile("new.cast", b'{"version":2,"width":80,"height":24}\n')
            request = self.requests.post("/", {"recording_file": cast})
            request.user = self.manager
            response = OplogRecordingUpload.as_view()(request, pk=self.entry.pk)
            self.assertEqual(json.loads(response.content)["result"], "success")

        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            recording = OplogEntryRecordingFactory(oplog_entry=self.entry)
            with self.while_competitor_waits_for_entry(replace):
                OplogEntryRecording.objects.select_for_update(nowait=True).get(pk=recording.pk)
                request = self.requests.post("/", {"fields": '[{"name":"recordings"}]'})
                request.user = self.manager
                response = OplogSanitize.as_view()(request, pk=self.entry.oplog_id_id)
                self.assertEqual(json.loads(response.content)["result"], "success")
                self.assertFalse(OplogEntryRecording.objects.filter(pk=recording.pk).exists())
            replacement = OplogEntryRecording.objects.get(oplog_entry=self.entry)
            self.assertNotEqual(replacement.pk, recording.pk)
            self.assertTrue(replacement.recording_file.storage.exists(replacement.recording_file.name))

    def sanitize_while_delete_waits(self, delete):
        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            recording = OplogEntryRecordingFactory(oplog_entry=self.entry)
            with self.while_competitor_waits_for_entry(delete):
                OplogEntryRecording.objects.select_for_update(nowait=True).get(pk=recording.pk)
                request = self.requests.post("/", {"fields": '[{"name":"recordings"}]'})
                request.user = self.manager
                response = OplogSanitize.as_view()(request, pk=self.entry.oplog_id_id)
                self.assertEqual(json.loads(response.content)["result"], "success")
            self.assertFalse(OplogEntry.objects.filter(pk=self.entry.pk).exists())

    def test_http_delete_waits_before_collecting_recording(self):
        def delete():
            request = self.requests.post("/")
            request.user = self.manager
            response = OplogEntryDelete.as_view()(request, pk=self.entry.pk)
            self.assertEqual(response.status_code, 302)

        self.sanitize_while_delete_waits(delete)

    def test_admin_bulk_delete_waits_before_collecting_recordings(self):
        def delete():
            view = OplogEntryAdmin(OplogEntry, admin.site)
            view.delete_queryset(self.requests.post("/"), OplogEntry.objects.filter(pk=self.entry.pk))

        self.sanitize_while_delete_waits(delete)

    def graphql_upload(self):
        view = GraphqlUploadOplogRecording()
        view.user_obj = self.manager
        cast = gzip.compress(b'{"version":2,"width":80,"height":24}\n')
        view.input = {
            "filename": "replacement.cast.gz",
            "file_base64": base64.b64encode(cast).decode(),
            "oplogEntryId": self.entry.pk,
        }
        return view.post(self.requests.post("/"))

    def test_graphql_validation_and_extraction_leave_entry_available(self):
        from ghostwriter.api import views

        def lock_from_another_session():
            try:
                with transaction.atomic():
                    OplogEntry.objects.select_for_update(nowait=True).get(pk=self.entry.pk)
            finally:
                connections.close_all()

        def probe(operation):
            def checked(*args):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(lock_from_another_session).result(timeout=10)
                return operation(*args)
            return checked

        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            with patch.object(views, "validate_cast_gzip_upload", probe(views.validate_cast_gzip_upload)):
                with patch.object(views, "extract_cast_text", probe(views.extract_cast_text)):
                    self.assertEqual(self.graphql_upload().status_code, 201)

    def test_graphql_rechecks_permission_after_extraction(self):
        def demote_user(_):
            type(self.manager).objects.filter(pk=self.manager.pk).update(role="user", is_superuser=False)
            return "", None

        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            original = OplogEntryRecordingFactory(oplog_entry=self.entry)
            with patch("ghostwriter.api.views.extract_cast_text", side_effect=demote_user):
                self.assertEqual(self.graphql_upload().status_code, 401)
            self.assertEqual(OplogEntryRecording.objects.get(oplog_entry=self.entry).pk, original.pk)

    def test_failed_graphql_replacement_preserves_recording_without_broadcast(self):
        with TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            original = OplogEntryRecordingFactory(oplog_entry=self.entry)
            with patch("ghostwriter.oplog.signals.get_channel_layer") as layer:
                send = layer.return_value.group_send = AsyncMock()
                with patch.object(OplogEntryRecording, "save", side_effect=OSError("storage failure")):
                    with self.assertRaisesRegex(OSError, "storage failure"):
                        self.graphql_upload()
                self.assertEqual(OplogEntryRecording.objects.get(oplog_entry=self.entry).pk, original.pk)
                self.assertTrue(original.recording_file.storage.exists(original.recording_file.name))
                self.assertTrue(self.entry.tags.filter(name="recording").exists())
                send.assert_not_awaited()
                with transaction.atomic():
                    response = self.graphql_upload()
                    self.assertEqual(response.status_code, 201)
                    send.assert_not_awaited()
                send.assert_awaited()
                replacement_id = json.loads(response.content)["id"]
                for call in send.await_args_list:
                    data = json.loads(call.args[1]["text"])["data"]
                    self.assertIn("recording", data["tags"])
                    self.assertIn(str(replacement_id), data["recording_url"])
