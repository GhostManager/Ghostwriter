# Standard Libraries
import logging
import os
from datetime import datetime, timezone
from unittest.mock import patch

# Django Imports
from django.db import IntegrityError
from django.test import TestCase

# Ghostwriter Libraries
from ghostwriter.factories import (
    EvidenceFactory,
    OplogEntryEvidenceFactory,
    OplogEntryFactory,
    OplogEntryRecordingFactory,
    OplogFactory,
)

logging.disable(logging.CRITICAL)


class OplogModelTests(TestCase):
    """Collection of tests for :model:`oplog.Oplog`."""

    @classmethod
    def setUpTestData(cls):
        cls.Oplog = OplogFactory._meta.model

    def test_crud_finding(self):
        # Create
        oplog = OplogFactory(name="Oplog 1")

        # Read
        self.assertEqual(oplog.name, "Oplog 1")
        self.assertEqual(oplog.pk, oplog.id)

        # Update
        oplog.name = "Updated Oplog"
        oplog.save()
        self.assertEqual(oplog.name, "Updated Oplog")

        # Delete
        oplog.delete()
        assert not self.Oplog.objects.all().exists()

    def test_get_safe_export_name_strips_path_components(self):
        oplog = OplogFactory(name=r"../nested\evil.csv")

        self.assertEqual(oplog.get_safe_export_name(), "evil.csv")

    def test_get_safe_export_name_falls_back_when_empty(self):
        oplog = OplogFactory(name="../")

        self.assertEqual(oplog.get_safe_export_name(), f"oplog-{oplog.pk}")


class OplogEntryModelTests(TestCase):
    """Collection of tests for :model:`oplog.OplogEntry`."""

    @classmethod
    def setUpTestData(cls):
        cls.OplogEntry = OplogEntryFactory._meta.model

    def test_missing_dates_default_to_one_instant(self):
        entry = OplogEntryFactory(start_date=None, end_date=None)
        entry.refresh_from_db()
        self.assertIsNotNone(entry.start_date)
        self.assertEqual(entry.start_date, entry.end_date)

    def test_crud_finding(self):
        # Create
        entry = OplogEntryFactory(tool="Rubeus.exe")

        # Read
        self.assertEqual(entry.tool, "Rubeus.exe")
        self.assertEqual(entry.pk, entry.id)

        # Update
        entry.tool = "Seatbelt.exe"
        entry.save()
        self.assertEqual(entry.tool, "Seatbelt.exe")

        # Delete
        entry.delete()
        assert not self.OplogEntry.objects.all().exists()

    def test_database_trigger_updates_timestamp_for_direct_entry_updates(self):
        """Database updates, including GraphQL mutations, refresh ``updated_at``."""
        entry = OplogEntryFactory()
        entry.refresh_from_db()
        original_updated_at = entry.updated_at

        self.OplogEntry.objects.filter(pk=entry.pk).update(
            tool="Updated through the database"
        )
        entry.refresh_from_db()

        self.assertGreater(entry.updated_at, original_updated_at)

    def test_database_trigger_ignores_unchanged_entry_saves(self):
        """Hasura event callbacks must not make an unchanged entry appear newer."""
        entry = OplogEntryFactory()
        entry.refresh_from_db()
        original_updated_at = entry.updated_at

        entry.save()
        entry.refresh_from_db()

        self.assertEqual(entry.updated_at, original_updated_at)

    def test_recording_change_updates_parent_entry_timestamp(self):
        entry = OplogEntryFactory()
        entry.refresh_from_db()
        original_updated_at = entry.updated_at

        OplogEntryRecordingFactory(oplog_entry=entry)
        entry.refresh_from_db()

        self.assertGreater(entry.updated_at, original_updated_at)

    @patch("ghostwriter.oplog.signals.timezone.now")
    def test_pre_save_signal(self, mock_now):
        expected_now = datetime(2026, 1, 15, 20, 30, 45, tzinfo=timezone.utc)
        mock_now.return_value = expected_now

        entry = OplogEntryFactory(start_date=None, end_date=None)
        entry.tool = "Rubeus.exe"
        entry.save()
        self.assertEqual(entry.start_date, expected_now)
        self.assertEqual(entry.end_date, expected_now)

    def test_invalid_dates(self):
        valid_start_date = datetime.now(timezone.utc)
        valid_end_date = datetime.now(timezone.utc)
        invalid_start_date = "2021-09-14 14:09"
        invalid_end_date = "Totally a Date"

        # Create new entry with valid dates
        entry = OplogEntryFactory(start_date=valid_start_date, end_date=valid_end_date)

        # Try invalid start date
        entry.start_date = invalid_start_date
        entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.start_date, valid_start_date)

        # Try invalid end date
        entry.end_date = invalid_end_date
        entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.end_date, valid_end_date)

    def test_tagging(self):
        tags = ["tag1", "tag2", "tag3"]
        entry = OplogEntryFactory(tags=tags)

        self.assertEqual(list(entry.tags.names()), tags)

        tags.append("tag4")
        entry.tags.add("tag4")
        entry.refresh_from_db()

        self.assertEqual(list(entry.tags.names()), tags)


class OplogEntryEvidenceModelTests(TestCase):
    """Collection of tests for :model:`oplog.OplogEntryEvidence`."""

    @classmethod
    def setUpTestData(cls):
        cls.OplogEntryEvidence = OplogEntryEvidenceFactory._meta.model

    def test_crud(self):
        # Create
        link = OplogEntryEvidenceFactory()
        self.assertIsNotNone(link.pk)

        # Read
        self.assertIsNotNone(link.oplog_entry)
        self.assertIsNotNone(link.evidence)

        # Delete
        link.delete()
        assert not self.OplogEntryEvidence.objects.all().exists()

    def test_unique_together(self):
        link = OplogEntryEvidenceFactory()
        with self.assertRaises(IntegrityError):
            OplogEntryEvidenceFactory(
                oplog_entry=link.oplog_entry,
                evidence=link.evidence,
            )

    def test_cascade_delete_entry(self):
        link = OplogEntryEvidenceFactory()
        entry = link.oplog_entry
        entry.delete()
        assert not self.OplogEntryEvidence.objects.filter(pk=link.pk).exists()

    def test_cascade_delete_evidence(self):
        link = OplogEntryEvidenceFactory()
        evidence = link.evidence
        evidence.delete()
        assert not self.OplogEntryEvidence.objects.filter(pk=link.pk).exists()

    def test_str(self):
        link = OplogEntryEvidenceFactory()
        self.assertIn(str(link.oplog_entry), str(link))

    def test_evidence_tag_added_on_link_create(self):
        """Creating an OplogEntryEvidence link adds 'evidence' tag to the OplogEntry."""
        link = OplogEntryEvidenceFactory()
        self.assertIn("evidence", list(link.oplog_entry.tags.names()))

    def test_evidence_tag_removed_when_last_link_deleted(self):
        """Deleting the last evidence link removes the 'evidence' tag from the OplogEntry."""
        link = OplogEntryEvidenceFactory()
        entry = link.oplog_entry
        link.delete()
        self.assertNotIn("evidence", list(entry.tags.names()))

    def test_evidence_tag_retained_when_other_links_remain(self):
        """Deleting one evidence link keeps the 'evidence' tag when other links remain."""
        link1 = OplogEntryEvidenceFactory()
        entry = link1.oplog_entry
        evidence2 = EvidenceFactory()
        _ = self.OplogEntryEvidence.objects.create(
            oplog_entry=entry, evidence=evidence2
        )
        # Now delete only one link; the tag should remain because the second link still exists
        link1.delete()
        self.assertIn("evidence", list(entry.tags.names()))

    def test_evidence_tag_removed_on_cascade_evidence_delete(self):
        """Deleting an Evidence record cascade-removes the tag when it was the last link."""
        link = OplogEntryEvidenceFactory()
        entry = link.oplog_entry
        link.evidence.delete()
        self.assertNotIn("evidence", list(entry.tags.names()))


class OplogEntryRecordingModelTests(TestCase):
    """Collection of tests for :model:`oplog.OplogEntryRecording`."""

    @classmethod
    def setUpTestData(cls):
        cls.OplogEntryRecording = OplogEntryRecordingFactory._meta.model

    def test_crud(self):
        recording = OplogEntryRecordingFactory()
        self.assertIsNotNone(recording.pk)
        self.assertTrue(recording.recording_file.name.endswith(".cast"))
        recording.delete()
        assert not self.OplogEntryRecording.objects.all().exists()

    def test_str(self):
        recording = OplogEntryRecordingFactory()
        self.assertIn(str(recording.oplog_entry_id), str(recording))

    def test_one_recording_per_entry(self):
        """A second recording cannot be created for the same entry (OneToOne)."""
        recording = OplogEntryRecordingFactory()
        with self.assertRaises(Exception):
            OplogEntryRecordingFactory(oplog_entry=recording.oplog_entry)

    def test_cascade_delete_on_entry_delete(self):
        """Deleting an OplogEntry cascade-deletes its recording."""
        recording = OplogEntryRecordingFactory()
        recording_id = recording.pk
        recording.oplog_entry.delete()
        assert not self.OplogEntryRecording.objects.filter(pk=recording_id).exists()

    def test_filename_property(self):
        recording = OplogEntryRecordingFactory()
        self.assertTrue(recording.filename.endswith(".cast"))

    def test_upload_path_includes_project_id(self):
        """The recording file is stored under the project-scoped recordings directory."""
        recording = OplogEntryRecordingFactory()
        project_id = str(recording.oplog_entry.oplog_id.project_id)
        self.assertIn(f"recordings/{project_id}/", recording.recording_file.name)

    def test_file_deleted_on_recording_delete(self):
        """Deleting an OplogEntryRecording removes the file from disk."""
        recording = OplogEntryRecordingFactory()
        file_path = recording.recording_file.path
        self.assertTrue(os.path.exists(file_path))
        with self.captureOnCommitCallbacks(execute=True):
            recording.delete()
        self.assertFalse(os.path.exists(file_path))

    def test_recording_tag_added_on_create(self):
        """Creating an OplogEntryRecording adds the 'recording' tag to the OplogEntry."""
        recording = OplogEntryRecordingFactory()
        self.assertIn("recording", list(recording.oplog_entry.tags.names()))

    def test_recording_tag_removed_on_delete(self):
        """Deleting an OplogEntryRecording removes the 'recording' tag from the OplogEntry."""
        recording = OplogEntryRecordingFactory()
        entry = recording.oplog_entry
        recording.delete()
        self.assertNotIn("recording", list(entry.tags.names()))

    def test_recording_tag_removed_on_cascade_entry_delete(self):
        """Deleting the OplogEntry does not raise an error for the recording tag signal."""
        recording = OplogEntryRecordingFactory()
        recording_id = recording.pk
        # Cascade-deleting the entry should not raise — the signal handles DoesNotExist
        recording.oplog_entry.delete()
        self.assertFalse(
            OplogEntryRecordingFactory._meta.model.objects.filter(
                pk=recording_id
            ).exists()
        )
