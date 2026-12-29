"""Exercise entry/child lock ordering using two PostgreSQL sessions."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import Queue
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.test import RequestFactory, TransactionTestCase
from django.utils import timezone

from ghostwriter.factories import MgrFactory, OplogEntryFactory, OplogEntryRecordingFactory
from ghostwriter.oplog.models import OplogEntry, OplogEntryClearedDate, OplogEntryRecording
from ghostwriter.oplog.views import OplogRecordingUpload, OplogSanitize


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
