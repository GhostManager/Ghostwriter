# Standard Libraries
import csv
import gzip
import io
import json
import logging
import os
import uuid
import zipfile
from datetime import datetime
from unittest.mock import patch

# Django Imports
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_str

# Ghostwriter Libraries
from ghostwriter.factories import (
    AdminFactory,
    EvidenceFactory,
    ExtraFieldModelFactory,
    ExtraFieldSpecFactory,
    MgrFactory,
    OplogEntryEvidenceFactory,
    OplogEntryFactory,
    OplogEntryRecordingFactory,
    OplogFactory,
    ProjectAssignmentFactory,
    ProjectFactory,
    ReportFactory,
    UserFactory,
)
from ghostwriter.oplog.models import (
    OplogEntryEvidence,
    OplogEntryRecording,
    OplogSanitization,
)
from ghostwriter.oplog.views import OplogExport
from ghostwriter.oplog.utils import (
    CAST_GZIP_TOO_LARGE_UPLOAD_MESSAGE,
    get_cast_decompressed_bytes,
    get_cast_parse_input_bytes,
)

logging.disable(logging.CRITICAL)

PASSWORD = "SuperNaturalReporting!"


def messages_in_response(response):
    messages = get_messages(response.wsgi_request)
    return ", ".join(str(msg) for msg in messages)


# Tests related to report modification actions


class OplogListViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogListView`."""

    @classmethod
    def setUpTestData(cls):
        cls.Oplog = OplogFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("oplog:index")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "oplog/oplog_list.html")

    def test_oplog_library_uses_shared_library_layout(self):
        OplogFactory.create_batch(2)
        response = self.client_mgr.get(self.uri)

        self.assertContains(response, 'class="library-page oplog-library-page d-grid gap-4"')
        self.assertContains(response, '<h2>Operation Logs</h2>')
        self.assertContains(response, 'class="library-results oplog-library-results"')
        self.assertContains(response, "library-table library-table-wide")
        self.assertContains(response, "library-tag library-tag-success")
        self.assertContains(
            response,
            'class="table-primary-link library-primary-link"',
            count=2,
        )
        self.assertNotContains(response, "buttonHolder")
        self.assertNotContains(response, 'id="oplog-library-results-title"')

    def test_oplog_list_exposes_json_export(self):
        oplog = OplogFactory()
        response = self.client_mgr.get(self.uri)
        export_url = reverse("oplog:oplog_export", kwargs={"pk": oplog.pk})

        self.assertContains(response, f'href="{export_url}?format=json"')
        self.assertContains(response, f'aria-label="Export {oplog.name} as JSON"')

    def test_oplog_list_values(self):
        OplogFactory.create_batch(5)
        test_log = self.Oplog.objects.all()[0]

        response = self.client_mgr.get(self.uri)
        self.assertIn("oplog_list", response.context)
        self.assertEqual(response.context["oplog_list"][0], self.Oplog.objects.all()[0])
        self.assertEqual(
            len(response.context["oplog_list"]), self.Oplog.objects.count()
        )

        ProjectAssignmentFactory(operator=self.user, project=test_log.project)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.context["oplog_list"][0], test_log)
        self.assertEqual(len(response.context["oplog_list"]), 1)


class OplogListEntriesTests(TestCase):
    """Collection of tests for :view:`oplog.OplogListEntries`."""

    @classmethod
    def setUpTestData(cls):
        cls.Oplog = OplogFactory._meta.model
        cls.OplogEntry = OplogEntryFactory._meta.model

        cls.oplog = OplogFactory()
        OplogEntryFactory.create_batch(5, oplog_id=cls.oplog)

        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("oplog:oplog_entries", kwargs={"pk": cls.oplog.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(operator=self.user, project=self.oplog.project)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "oplog/oplog_detail.html")

    def test_view_exposes_csv_and_json_export_format_controls(self):
        response = self.client_mgr.get(self.uri)

        self.assertContains(response, 'name="export-format"')
        self.assertContains(response, 'id="export-format-csv"')
        self.assertContains(response, 'id="export-format-json"')
        self.assertContains(response, 'value="csv" checked')
        self.assertContains(response, 'value="json"')
        self.assertContains(response, 'id="export-include-output"')

    def test_view_includes_entry_defaults_controls(self):
        response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="entryDefaultsButton"')
        self.assertContains(response, 'id="oplog-entry-defaults-modal"')
        self.assertContains(response, 'id="defaultSourceInput"')
        self.assertContains(response, 'id="defaultDestinationInput"')
        self.assertContains(response, 'id="defaultUserContextInput"')
        self.assertContains(response, 'id="clearEntryDefaultsBtn"')
        self.assertContains(response, "Source, Destination, and User Context")
        self.assertContains(response, "Defaults remain on this page")
        self.assertContains(response, "They do not overwrite existing or copied entries")
        self.assertNotContains(response, "data-user-id=")

    def test_view_uses_refreshed_quick_reference_modal(self):
        response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="modal fade oplog-help-modal"')
        self.assertContains(response, 'class="oplog-help-topic-grid"')
        self.assertContains(response, 'class="oplog-help-status is-connected"')
        self.assertContains(response, 'class="oplog-help-status is-disconnected"')
        self.assertContains(response, 'class="modal-footer oplog-help-modal-footer"')

    def test_view_uses_accessible_split_view_controls_and_states(self):
        response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="oplog-page-heading"')
        self.assertContains(response, 'id="oplog-page-title"')
        self.assertContains(response, self.oplog.name)
        self.assertContains(response, 'aria-label="Log status"')
        self.assertContains(response, f"Log ID #{self.oplog.pk}")
        self.assertContains(response, 'id="columnSelectDropdown"')
        self.assertContains(response, 'aria-controls="columnSelect"')
        self.assertContains(response, 'class="fas fa-plus-square"')
        self.assertContains(response, 'class="fas fa-angle-double-right oplog-columns-icon"')
        self.assertContains(response, 'class="fas fa-sync"')
        self.assertContains(response, 'aria-label="Clear entry filter"')
        self.assertContains(response, 'id="oplogEmptyTitle"')
        self.assertContains(response, 'id="oplogEmptyAction"')
        self.assertContains(response, 'role="separator"')
        self.assertContains(response, 'aria-orientation="vertical"')
        self.assertContains(response, 'id="oplog-entry-delete-modal"')
        self.assertContains(response, 'id="confirmOplogEntryDelete"')
        self.assertContains(response, 'id="confirm-sanitize-modal"')
        self.assertContains(response, 'id="confirm-sanitize-modal-label"')
        self.assertContains(response, 'id="sanitize-modal-error"')
        self.assertContains(response, 'id="sanitize-checklist-fields"')
        self.assertContains(response, "Sanitize selected fields")
        self.assertContains(response, "bootstrap.Modal.getOrCreateInstance")
        self.assertContains(response, "pageScrollPosition")
        self.assertContains(response, "window.scrollTo(pageScrollPosition.left, pageScrollPosition.top)")
        self.assertContains(response, 'data-sanitize-url=')
        self.assertNotContains(response, 'data-bs-target="#confirm-sanitize-modal"')
        self.assertContains(
            response,
            'class="btn-close destructive-confirmation-close"',
            count=2,
        )
        self.assertNotContains(response, 'class="close')
        self.assertNotContains(response, 'input-group-prepend')
        self.assertNotContains(response, 'input-group-append')
        self.assertContains(
            response,
            'class="modal fade destructive-confirmation-modal sanitize-modal" id="confirm-sanitize-modal"',
        )
        self.assertContains(response, 'class="modal fade destructive-confirmation-modal"')
        self.assertContains(response, "Delete permanently")
        self.assertContains(response, "Ctrl+N")
        self.assertContains(response, "Cmd+N")
        self.assertNotContains(response, "Alt+N")
        self.assertNotContains(response, "Jump to Project")

    def test_view_exposes_active_time_zone(self):
        with timezone.override("America/Los_Angeles"):
            response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-time-zone="America/Los_Angeles"')

    @override_settings(DATE_FORMAT="Y/m/d")
    @patch(
        "ghostwriter.context_processors.get_editor_shortcuts_date_config",
        return_value={
            "date": "2026/07/21",
            "expiresAt": 1784707200000,
            "serverTime": 1784678400000,
            "refreshUrl": "/ajax/editor-shortcuts/date",
        },
    )
    def test_view_documents_date_time_shortcuts(self, _mock_date_config):
        response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "@now")
        self.assertContains(response, "@time")
        self.assertContains(response, "@today")
        self.assertContains(response, "@date")
        self.assertContains(response, 'id="gw-current-date"')
        self.assertContains(response, '"2026/07/21"')

    def test_view_displays_last_sanitization(self):
        OplogSanitization.objects.create(
            oplog=self.oplog,
            sanitized_by=self.mgr_user,
            sanitized_by_name=self.mgr_user.username,
            fields=["output", "recordings"],
        )

        response = self.client_mgr.get(self.uri)

        self.assertContains(response, 'id="oplog-sanitization-status"')
        self.assertContains(response, "Output")
        self.assertContains(response, "Recordings")
        self.assertContains(response, self.mgr_user.username)

    def test_view_displays_silenced_notifications_status(self):
        self.oplog.mute_notifications = True
        self.oplog.save(update_fields=["mute_notifications"])

        response = self.client_mgr.get(self.uri)

        self.assertContains(response, 'id="oplog-notification-status"')
        self.assertContains(response, "Notifications silenced")

    def test_view_warns_when_entry_changes_after_sanitization(self):
        OplogSanitization.objects.create(
            oplog=self.oplog,
            sanitized_by=self.mgr_user,
            sanitized_by_name=self.mgr_user.username,
            fields=["output"],
        )
        self.OplogEntry.objects.filter(oplog_id=self.oplog).update(
            output="Edited after sanitization"
        )

        response = self.client_mgr.get(self.uri)

        self.assertContains(
            response, "Changes were made to entries after this sanitization."
        )


class OplogEntriesImportTests(TestCase):
    """Collection of tests for :view:`oplog.OplogEntriesImport`."""

    filename = "oplog_import_test.csv"
    update_filename = "oplog_import_test_update.csv"

    fieldnames = [
        "entry_identifier",
        "start_date",
        "end_date",
        "source_ip",
        "dest_ip",
        "tool",
        "user_context",
        "command",
        "description",
        "output",
        "comments",
        "operator_name",
        "oplog_id",
        "tags",
        "extra_fields",
    ]

    def build_row(
        self,
        entry,
        tool=None,
        use_entry_identifier=True,
        entry_identifier=None,
        oplog_id=None,
    ):
        """Build a row for the simulated CSV file with the option to override certain fields for test cases."""
        row = {}
        for field in self.fieldnames:
            if field == "oplog_id":
                if oplog_id:
                    row[field] = oplog_id
                else:
                    row[field] = self.oplog.id
            elif field == "tool":
                if tool:
                    row[field] = tool
                else:
                    row[field] = entry.tool
            elif field == "entry_identifier":
                if use_entry_identifier:
                    if entry_identifier:
                        row[field] = entry_identifier
                    else:
                        row[field] = entry.entry_identifier
                else:
                    row[field] = None
            else:
                row[field] = getattr(entry, field)
        return row

    @classmethod
    def setUpTestData(cls):
        cls.Oplog = OplogFactory._meta.model
        cls.OplogEntry = OplogEntryFactory._meta.model

        cls.oplog = OplogFactory()
        cls.num_of_entries = 5
        for _ in range(cls.num_of_entries):
            OplogEntryFactory(oplog_id=cls.oplog)

        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("oplog:oplog_import")
        cls.redirect_uri = reverse("oplog:oplog_entries", kwargs={"pk": cls.oplog.pk})
        cls.failure_redirect_uri = reverse("oplog:oplog_import")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def tearDown(self):
        # Cleanup for CSV files
        if os.path.exists(self.filename):
            os.remove(self.filename)
        if os.path.exists(self.update_filename):
            os.remove(self.update_filename)

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "oplog/oplog_import.html")
        self.assertContains(response, "No operation logs available")
        self.assertContains(response, reverse("oplog:oplog_create_no_project"))
        self.assertNotContains(response, 'id="oplog_log"')
        self.assertContains(
            response,
            'class="instruction-panel oplog-import-reference-card"',
            count=2,
        )
        self.assertContains(response, "Required and optional headers")
        self.assertContains(
            response,
            "The <code>output</code> and <code>extra_fields</code> columns are optional",
        )
        self.assertContains(response, "Timestamp format")
        self.assertContains(response, 'class="oplog-import-page"')
        self.assertContains(response, "Import entries")
        self.assertContains(response, 'class="oplog-import-reference"')
        self.assertNotContains(response, "alert alert-success")

        manager_response = self.client_mgr.get(self.uri)
        self.assertContains(manager_response, 'class="oplog-import-form"')
        self.assertContains(manager_response, 'id="oplog_log"')
        self.assertContains(manager_response, 'id="csv_file"')
        self.assertContains(manager_response, 'id="oplog-import-file-name"')
        self.assertContains(manager_response, 'class="resource-file-input"')
        self.assertContains(manager_response, 'class="resource-file-label"')
        self.assertNotContains(manager_response, 'custom-file-input')
        self.assertNotContains(manager_response, 'custom-file-label')
        self.assertContains(manager_response, "What happens next")
        self.assertContains(manager_response, "Import safely")
        self.assertNotContains(manager_response, "No operation logs available")

    def test_view_uri_with_log_id(self):
        response = self.client_auth.get(f"{self.uri}?log={self.oplog.id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("initial_log", response.context)
        self.assertEqual(response.context["initial_log"], None)

        response = self.client_mgr.get(f"{self.uri}?log={self.oplog.id}")
        self.assertEqual(response.context["initial_log"], self.oplog)

        response = self.client_mgr.get(f"{self.uri}?log=999")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["initial_log"], None)

    def test_import_updates_existing_entries_and_adds_new_entries(self):
        with open(self.filename, "w") as csvfile:
            writer = csv.DictWriter(
                csvfile,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            writer.writeheader()
            for entry in self.OplogEntry.objects.all():
                row = self.build_row(entry)
                writer.writerow(row)

        with open(self.filename, "r") as csvfile:
            response = self.client_mgr.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.redirect_uri)
            self.assertEqual(self.OplogEntry.objects.count(), self.num_of_entries)

        with open(self.filename, "r") as csvfile:
            response = self.client_auth.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.failure_redirect_uri)
            self.assertEqual(self.OplogEntry.objects.count(), self.num_of_entries)

        ProjectAssignmentFactory(operator=self.user, project=self.oplog.project)
        with open(self.filename, "r") as csvfile:
            response = self.client_auth.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.redirect_uri)
            self.assertEqual(self.OplogEntry.objects.count(), self.num_of_entries)

        with open(self.update_filename, "w") as updatecsv:
            update_writer = csv.DictWriter(
                updatecsv,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            update_writer.writeheader()

            entry = self.OplogEntry.objects.all().first()
            row = self.build_row(entry, tool="new_tool")
            update_writer.writerow(row)

            new_entry = OplogEntryFactory(oplog_id=self.oplog)
            row = self.build_row(new_entry)
            update_writer.writerow(row)
            new_entry.delete()

        with open(self.update_filename, "r") as updatecsv:
            response = self.client_mgr.post(
                self.uri, {"csv_file": updatecsv, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.redirect_uri)
            self.assertEqual(self.OplogEntry.objects.count(), self.num_of_entries + 1)
            entry.refresh_from_db()
            self.assertEqual(entry.tool, "new_tool")

    def test_oplog_id_override(self):
        """Test that the ``oplog_id`` field is overridden when importing."""
        with open(self.filename, "w") as csvfile:
            writer = csv.DictWriter(
                csvfile,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
            )
            writer.writeheader()
            for entry in self.OplogEntry.objects.all():
                row = self.build_row(entry, oplog_id=9000)
                writer.writerow(row)

        with open(self.filename, "r") as csvfile:
            response = self.client_mgr.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.redirect_uri)
            self.assertEqual(
                self.OplogEntry.objects.filter(oplog_id=self.oplog).count(),
                self.num_of_entries,
            )
            self.assertEqual(self.OplogEntry.objects.filter(oplog_id=9000).count(), 0)
            messages = list(get_messages(response.wsgi_request))
            self.assertEqual(str(messages[0]), "Successfully imported log data.")

    def test_import_accepts_csv_without_output_column(self):
        """Test imports can omit output without overwriting existing output."""
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        entry.output = "Existing command output"
        entry.save(update_fields=["output"])
        fieldnames = [field for field in self.fieldnames if field != "output"]

        with open(self.filename, "w") as csvfile:
            writer = csv.DictWriter(
                csvfile,
                fieldnames=fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            writer.writeheader()
            row = self.build_row(entry)
            row.pop("output")
            writer.writerow(row)

        with open(self.filename, "r") as csvfile:
            response = self.client_mgr.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.redirect_uri)
        entry.refresh_from_db()
        self.assertEqual(entry.output, "Existing command output")

    def test_empty_csv_and_file_with_invalid_dimensions(self):
        """Test an invalid csv file is handled gracefully."""
        with open(self.update_filename, "w+") as updatecsv:
            response = self.client_mgr.post(
                self.uri, {"csv_file": updatecsv, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.failure_redirect_uri)
            messages = list(get_messages(response.wsgi_request))
            self.assertEqual(
                str(messages[0]),
                "Your log file needs the required header row and at least one entry.",
            )

        with open(self.filename, "w") as csvfile:
            writer = csv.DictWriter(
                csvfile,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            for entry in self.OplogEntry.objects.all():
                row = self.build_row(entry)
                writer.writerow(row)

        with open(self.filename, "r") as csvfile:
            response = self.client_mgr.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.failure_redirect_uri)
            messages = list(get_messages(response.wsgi_request))
            self.assertEqual(
                str(messages[0]),
                "Your log file needs the required header row and at least one entry.",
            )

    def test_handling_entry_identifier(self):
        """Test import happens correctly when the ``entry_identifier`` field is null or a value already in the log."""
        starting_entries = self.OplogEntry.objects.filter(oplog_id=self.oplog).count()
        entry = self.OplogEntry.objects.all().first()
        another_entry = self.OplogEntry.objects.all().last()

        with open(self.update_filename, "w") as updatecsv:
            update_writer = csv.DictWriter(
                updatecsv,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            update_writer.writeheader()
            update_writer.writerow(
                self.build_row(entry, entry_identifier=another_entry.entry_identifier)
            )

        with open(self.update_filename, "r") as updatecsv:
            response = self.client_mgr.post(
                self.uri, {"csv_file": updatecsv, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.redirect_uri)
            self.assertEqual(
                self.OplogEntry.objects.filter(oplog_id=self.oplog).count(),
                starting_entries,
            )

        os.remove(self.update_filename)

        with open(self.update_filename, "w") as updatecsv:
            update_writer = csv.DictWriter(
                updatecsv,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            update_writer.writeheader()
            update_writer.writerow(
                self.build_row(entry, entry_identifier=another_entry.entry_identifier)
            )
            update_writer.writerow(self.build_row(another_entry))

        with open(self.update_filename, "r") as updatecsv:
            response = self.client_mgr.post(
                self.uri, {"csv_file": updatecsv, "oplog_id": entry.oplog_id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.failure_redirect_uri)

        with open(self.filename, "w") as csvfile:
            writer = csv.DictWriter(
                csvfile,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            writer.writeheader()
            writer.writerow(self.build_row(entry, use_entry_identifier=False))

        with open(self.filename, "r") as csvfile:
            response = self.client_mgr.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(
                response, self.redirect_uri, msg_prefix=messages_in_response(response)
            )
            self.assertEqual(
                self.OplogEntry.objects.filter(oplog_id=self.oplog).count(),
                starting_entries + 1,
            )

    def test_naive_timestamp(self):
        """Test that a naive timestamp is made timezone-aware during import."""
        entry = self.OplogEntry.objects.all().first()
        entry.start_date = datetime.now()
        entry.end_date = datetime.now()

        with open(self.filename, "w") as csvfile:
            writer = csv.DictWriter(
                csvfile,
                fieldnames=self.fieldnames,
                quoting=csv.QUOTE_MINIMAL,
                escapechar="\\",
                delimiter=",",
            )
            writer.writeheader()
            writer.writerow(self.build_row(entry))

        with open(self.filename, "r") as csvfile:
            response = self.client_mgr.post(
                self.uri, {"csv_file": csvfile, "oplog_id": self.oplog.id}
            )
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(response, self.redirect_uri)
            self.assertEqual(
                self.OplogEntry.objects.filter(oplog_id=self.oplog).count(),
                self.num_of_entries,
            )


class OplogCreateViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory(complete=False)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("oplog:oplog_create_no_project")
        cls.project_uri = reverse("oplog:oplog_create", kwargs={"pk": cls.project.pk})
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        ProjectFactory.create_batch(5, complete=False)
        ProjectFactory.create_batch(5, complete=True)

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uri_with_project_exists_at_desired_location(self):
        response = self.client_auth.get(self.project_uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["form"].fields["project"].queryset), 1)
        self.assertEqual(
            response.context["form"].fields["project"].queryset[0], self.project
        )

        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["form"].fields["project"].queryset), 6)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "oplog/oplog_form.html")
        self.assertContains(response, "Select the project for this log")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("project", response.context)
        self.assertEqual(response.context["cancel_link"], reverse("oplog:index"))
        self.assertEqual(response.context["project"], "")

    def test_custom_context_exists_with_project(self):
        response = self.client_mgr.get(self.project_uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("rolodex:project_detail", kwargs={"pk": self.project.pk}),
        )
        self.assertEqual(response.context["project"], self.project)

    def test_custom_context_changes_for_project(self):
        response = self.client_mgr.get(self.project_uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("rolodex:project_detail", kwargs={"pk": self.project.pk}),
        )

    def test_form_with_no_active_projects(self):
        self.project.complete = True
        self.project.save()

        response = self.client_auth.get(self.uri)
        self.assertInHTML(
            '<option value="" selected>-- No Active Projects --</option>',
            response.content.decode(),
        )

        self.project.complete = False
        self.project.save()


class OplogMuteToggleViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogMuteToggle`."""

    @classmethod
    def setUpTestData(cls):
        cls.log = OplogFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.admin_user = UserFactory(password=PASSWORD, role="admin")
        cls.uri = reverse("oplog:ajax_oplog_mute_toggle", kwargs={"pk": cls.log.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.client_admin = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_admin.login(
                username=self.admin_user.username, password=PASSWORD
            )
        )

    def test_view_uri_exists_at_desired_location(self):
        data = {
            "result": "success",
            "message": "Log monitor notifications have been muted.",
            "toggle": 1,
        }
        self.log.mute_notifications = False
        self.log.save()

        response = self.client_mgr.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(force_str(response.content), data)

        self.log.refresh_from_db()
        self.assertEqual(self.log.mute_notifications, True)

        data = {
            "result": "success",
            "message": "Log monitor notifications have been unmuted.",
            "toggle": 0,
        }
        response = self.client_mgr.post(self.uri)
        self.assertJSONEqual(force_str(response.content), data)

        self.log.refresh_from_db()
        self.assertEqual(self.log.mute_notifications, False)

    def test_view_requires_login(self):
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_permissions(self):
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 403)
        data = {
            "result": "error",
            "message": "Only a manager or admin can mute notifications.",
        }
        self.assertJSONEqual(force_str(response.content), data)

        response = self.client_mgr.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertIn("success", force_str(response.content))

        response = self.client_admin.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertIn("success", force_str(response.content))

        response = self.client_mgr.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertIn("success", force_str(response.content))


class OplogEntryUpdateViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogEntryUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.log = OplogFactory()
        cls.entry = OplogEntryFactory(oplog_id=cls.log)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("oplog:oplog_entry_update", kwargs={"pk": cls.entry.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_permissions(self):
        response = self.client_auth.get(
            self.uri, **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        )
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(operator=self.user, project=self.log.project)

        response = self.client_auth.get(
            self.uri, **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        )
        self.assertEqual(response.status_code, 200)

        response = self.client_mgr.get(
            self.uri, **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        )
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_ajax_template(self):
        response = self.client_mgr.get(
            self.uri, **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "oplog/snippets/oplogentry_form_inner.html")

    def test_ajax_form_includes_end_date_now_button(self):
        response = self.client_mgr.get(
            self.uri, **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "js-set-oplog-end-date-now")
        self.assertContains(response, "Set end date and time to now")

    def test_ajax_form_uses_tabbed_entry_editor(self):
        response = self.client_mgr.get(
            self.uri, **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="oplog-entry-tab-bar"')
        self.assertContains(response, "Activity")
        self.assertContains(response, "Notes &amp; Output")
        self.assertContains(response, "Save Entry")
        self.assertContains(response, "oplog-entry-form-actions")

        activity_markup = force_str(response.content).split('id="tab-pane-activity"', 1)[1]
        activity_markup = activity_markup.split('id="tab-pane-notes-output"', 1)[0]
        self.assertIn('id="id_command"', activity_markup)
        self.assertIn('id="id_operator_name"', activity_markup)
        self.assertIn('id="id_entry_identifier"', activity_markup)
        self.assertNotIn('id="id_output"', activity_markup)
        self.assertLess(
            activity_markup.index('id="id_command"'),
            activity_markup.index('id="id_operator_name"'),
        )
        self.assertLess(
            activity_markup.index('id="id_command"'),
            activity_markup.index('id="id_entry_identifier"'),
        )


class OplogExportViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogExport`."""

    @classmethod
    def setUpTestData(cls):
        cls.Oplog = OplogFactory._meta.model
        cls.OplogEntry = OplogEntryFactory._meta.model

        cls.oplog = OplogFactory()
        OplogEntryFactory.create_batch(5, oplog_id=cls.oplog)

        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("oplog:oplog_export", kwargs={"pk": cls.oplog.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def _get_zip_export(self, include):
        response = self.client_mgr.get(f"{self.uri}?include={include}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get("Content-Type"), "application/zip")
        return response, zipfile.ZipFile(
            io.BytesIO(b"".join(response.streaming_content))
        )

    def _assert_single_csv_file(self, zf):
        self.assertIn("manifest.json", zf.namelist())
        csv_files = [name for name in zf.namelist() if name.endswith(".csv")]
        self.assertEqual(len(csv_files), 1)
        return csv_files[0]

    def _read_zip_csv(self, zf, csv_name):
        with zf.open(csv_name) as csv_file:
            reader = csv.DictReader(io.TextIOWrapper(csv_file, encoding="utf-8"))
            return reader.fieldnames, list(reader)

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(operator=self.user, project=self.oplog.project)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_csv_only_export(self):
        """GET without ?include returns a plain CSV with no attachment columns."""
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get("Content-Type"), "text/csv")
        content = response.content.decode("utf-8")
        reader = csv.DictReader(io.StringIO(content))
        self.assertIsNotNone(reader.fieldnames)
        self.assertNotIn("recordings", reader.fieldnames)
        self.assertNotIn("evidence", reader.fieldnames)
        self.assertNotIn("output", reader.fieldnames)
        self.assertIn("oplog_id", reader.fieldnames)
        self.assertIn("tags", reader.fieldnames)
        rows = list(reader)
        self.assertEqual(len(rows), 5)

    def test_json_export_omits_command_output(self):
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        entry.output = "first output line\nsecond output line"
        entry.save(update_fields=["output"])

        response = self.client_mgr.get(f"{self.uri}?format=json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get("Content-Type"), "application/json")
        self.assertIn('filename="', response.get("Content-Disposition"))
        self.assertIn(".json", response.get("Content-Disposition"))

        payload = response.json()
        self.assertEqual(set(payload), {"data"})
        self.assertEqual(len(payload["data"]["oplog"]), 1)
        exported_entries = payload["data"]["oplog"][0]["entries"]
        exported_entry = next(
            item for item in exported_entries if item["id"] == entry.id
        )
        self.assertEqual(
            set(exported_entry),
            {
                "command",
                "description",
                "destIp",
                "endDate",
                "extraFields",
                "id",
                "operatorName",
                "sourceIp",
                "startDate",
                "tool",
                "userContext",
                "updatedAt",
            },
        )
        self.assertEqual(exported_entry["command"], entry.command)
        self.assertNotIn("output", exported_entry)
        self.assertNotIn("first output line", response.content.decode("utf-8"))

    def test_csv_export_includes_command_output_when_requested(self):
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        entry.output = "first output line\r\nsecond output line\t\x1b[31m"
        entry.save(update_fields=["output"])

        response = self.client_mgr.get(f"{self.uri}?include_output=true")

        self.assertEqual(len(response.content.decode("utf-8").splitlines()), 6)
        reader = csv.DictReader(io.StringIO(response.content.decode("utf-8")))
        self.assertIn("output", reader.fieldnames)
        rows = list(reader)
        exported_entry = next(
            row for row in rows if row["entry_identifier"] == entry.entry_identifier
        )
        self.assertEqual(
            exported_entry["output"],
            "first output line\\r\\nsecond output line\\t\\x1b[31m",
        )

    def test_json_export_includes_command_output_when_requested(self):
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        entry.output = "first output line\nsecond output line"
        entry.save(update_fields=["output"])

        response = self.client_mgr.get(f"{self.uri}?format=json&include_output=true")

        exported_entries = response.json()["data"]["oplog"][0]["entries"]
        exported_entry = next(item for item in exported_entries if item["id"] == entry.id)
        self.assertEqual(exported_entry["output"], entry.output)

    def test_csv_export_sanitizes_filename(self):
        self.oplog.name = r"../reports\evil"
        self.oplog.save()

        response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertIn('filename="evil.csv"', response.get("Content-Disposition"))

    def test_csv_export_does_not_duplicate_csv_extension(self):
        self.oplog.name = r"../reports\evil.csv"
        self.oplog.save()

        response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertIn('filename="evil.csv"', response.get("Content-Disposition"))
        self.assertNotIn('filename="evil.csv.csv"', response.get("Content-Disposition"))

    def test_json_export_does_not_duplicate_json_extension(self):
        self.oplog.name = r"../reports\evil.json"
        self.oplog.save()

        response = self.client_mgr.get(f"{self.uri}?format=json")

        self.assertEqual(response.status_code, 200)
        self.assertIn('filename="evil.json"', response.get("Content-Disposition"))
        self.assertNotIn(
            'filename="evil.json.json"', response.get("Content-Disposition")
        )

    def test_csv_export_escapes_quotes_in_content_disposition_filename(self):
        self.oplog.name = r'../reports/evil"name'
        self.oplog.save()

        response = self.client_mgr.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertIn(r'filename="evil\"name.csv"', response.get("Content-Disposition"))

    def test_export_rejects_invalid_include_values(self):
        """GET with an unsupported include value returns HTTP 400."""
        response = self.client_mgr.get(f"{self.uri}?include=recording")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get("Content-Type"), "text/plain")
        self.assertIn(
            "Invalid include value(s): recording", force_str(response.content)
        )

    def test_export_rejects_invalid_format(self):
        response = self.client_mgr.get(f"{self.uri}?format=xml")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get("Content-Type"), "text/plain")
        self.assertIn("Invalid export format: xml", force_str(response.content))

    def test_export_rejects_invalid_include_output_value(self):
        response = self.client_mgr.get(f"{self.uri}?include_output=yes")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get("Content-Type"), "text/plain")
        self.assertIn(
            "Invalid include_output value: yes", force_str(response.content)
        )

    def test_json_export_with_attachments_returns_zip(self):
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        entry.output = "recorded command output"
        entry.save(update_fields=["output"])
        evidence = EvidenceFactory()
        OplogEntryEvidenceFactory(oplog_entry=entry, evidence=evidence)

        response = self.client_mgr.get(
            f"{self.uri}?format=json&include=evidence&include_output=true"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get("Content-Type"), "application/zip")
        self.assertIn("_attachments.zip", response.get("Content-Disposition"))
        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as zf:
            json_files = [
                name
                for name in zf.namelist()
                if name.endswith(".json") and name != "manifest.json"
            ]
            self.assertEqual(len(json_files), 1)
            payload = json.loads(zf.read(json_files[0]))
            self.assertIn("data", payload)
            exported_entries = payload["data"]["oplog"][0]["entries"]
            exported_entry = next(
                item for item in exported_entries if item["id"] == entry.id
            )
            self.assertEqual(exported_entry["output"], entry.output)
            expected_evidence_name = (
                f"evidence/{entry.id}_{os.path.basename(evidence.document.name)}"
            )
            self.assertIn(expected_evidence_name, zf.namelist())
            manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(
                manifest["entries"][str(entry.id)]["evidence"], [expected_evidence_name]
            )

    def test_json_zip_reserves_manifest_member_name(self):
        self.oplog.name = "manifest"
        self.oplog.save()
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        evidence = EvidenceFactory()
        OplogEntryEvidenceFactory(oplog_entry=entry, evidence=evidence)

        response = self.client_mgr.get(f"{self.uri}?format=json&include=evidence")

        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as zf:
            self.assertEqual(zf.namelist().count("manifest.json"), 1)
            self.assertIn("oplog-entries.json", zf.namelist())
            payload = json.loads(zf.read("oplog-entries.json"))
            self.assertIn("data", payload)

    def test_json_zip_uses_entries_packaged_with_attachments(self):
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        evidence = EvidenceFactory()
        OplogEntryEvidenceFactory(oplog_entry=entry, evidence=evidence)
        original_write_file_to_zip = OplogExport._write_file_to_zip
        added_entries = []

        def write_file_and_add_entry(view, zf, field_file, arcname):
            if not added_entries:
                added_entries.append(OplogEntryFactory(oplog_id=self.oplog))
            return original_write_file_to_zip(view, zf, field_file, arcname)

        with patch.object(
            OplogExport, "_write_file_to_zip", new=write_file_and_add_entry
        ):
            response = self.client_mgr.get(f"{self.uri}?format=json&include=evidence")

        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as zf:
            json_file = next(
                name
                for name in zf.namelist()
                if name.endswith(".json") and name != "manifest.json"
            )
            payload = json.loads(zf.read(json_file))
            exported_ids = {
                exported_entry["id"]
                for exported_entry in payload["data"]["oplog"][0]["entries"]
            }
            self.assertNotIn(added_entries[0].id, exported_ids)

    def test_export_with_recordings(self):
        """GET with ?include=recordings returns a ZIP whose CSV has a recordings column."""
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        recording = OplogEntryRecordingFactory(oplog_entry=entry)

        _, zf = self._get_zip_export("recordings")
        with zf:
            csv_name = self._assert_single_csv_file(zf)
            archive_names = zf.namelist()
            recording_files = [
                name for name in archive_names if name.startswith("recordings/")
            ]
            self.assertEqual(len(recording_files), 1)
            self.assertFalse(
                any(name.startswith("evidence/") for name in archive_names)
            )

            expected_recording_name = f"recordings/{entry.id}_{os.path.basename(recording.recording_file.name)}"
            self.assertIn(expected_recording_name, recording_files)

            fieldnames, rows = self._read_zip_csv(zf, csv_name)
            self.assertIn("recordings", fieldnames)
            self.assertNotIn("evidence", fieldnames)
            self.assertEqual(len(rows), 5)

            row = next(
                row for row in rows if row["entry_identifier"] == entry.entry_identifier
            )
            self.assertEqual(row["recordings"], expected_recording_name)

            manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(
                manifest["entries"][str(entry.id)]["recordings"],
                [expected_recording_name],
            )
            self.assertEqual(manifest["entries"][str(entry.id)]["evidence"], [])

    def test_csv_zip_sanitizes_command_output(self):
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        entry.output = "first output line\nsecond output line\x1b[31m"
        entry.save(update_fields=["output"])
        OplogEntryRecordingFactory(oplog_entry=entry)

        response = self.client_mgr.get(
            f"{self.uri}?include=recordings&include_output=true"
        )

        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as zf:
            csv_name = self._assert_single_csv_file(zf)
            _, rows = self._read_zip_csv(zf, csv_name)
            exported_entry = next(
                row
                for row in rows
                if row["entry_identifier"] == entry.entry_identifier
            )
            self.assertEqual(
                exported_entry["output"],
                "first output line\\nsecond output line\\x1b[31m",
            )

    def test_zip_export_sanitizes_csv_member_name(self):
        self.oplog.name = r"..\nested/evil"
        self.oplog.save()

        response, zf = self._get_zip_export("recordings")
        with zf:
            csv_name = self._assert_single_csv_file(zf)

            self.assertEqual(csv_name, "evil.csv")
            self.assertNotIn("/", csv_name)
            self.assertNotIn("\\", csv_name)
            self.assertIn(
                'filename="evil_attachments.zip"', response.get("Content-Disposition")
            )

    def test_zip_export_does_not_duplicate_csv_member_extension(self):
        self.oplog.name = r"..\nested/evil.csv"
        self.oplog.save()

        _, zf = self._get_zip_export("recordings")
        with zf:
            csv_name = self._assert_single_csv_file(zf)
            self.assertEqual(csv_name, "evil.csv")

    def test_export_with_evidence(self):
        """GET with ?include=evidence returns a ZIP whose CSV has an evidence column."""
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        evidence = EvidenceFactory()
        OplogEntryEvidenceFactory(oplog_entry=entry, evidence=evidence)

        _, zf = self._get_zip_export("evidence")
        with zf:
            csv_name = self._assert_single_csv_file(zf)
            archive_names = zf.namelist()
            evidence_files = [
                name for name in archive_names if name.startswith("evidence/")
            ]
            self.assertEqual(len(evidence_files), 1)
            self.assertFalse(
                any(name.startswith("recordings/") for name in archive_names)
            )

            expected_evidence_name = (
                f"evidence/{entry.id}_{os.path.basename(evidence.document.name)}"
            )
            self.assertIn(expected_evidence_name, evidence_files)

            fieldnames, rows = self._read_zip_csv(zf, csv_name)
            self.assertNotIn("recordings", fieldnames)
            self.assertIn("evidence", fieldnames)
            self.assertEqual(len(rows), 5)

            row = next(
                row for row in rows if row["entry_identifier"] == entry.entry_identifier
            )
            self.assertEqual(row["evidence"], expected_evidence_name)

            manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(manifest["entries"][str(entry.id)]["recordings"], [])
            self.assertEqual(
                manifest["entries"][str(entry.id)]["evidence"], [expected_evidence_name]
            )

    def test_export_with_recordings_and_evidence(self):
        """GET with ?include=recordings,evidence includes both columns and both file folders."""
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        recording = OplogEntryRecordingFactory(oplog_entry=entry)
        evidence = EvidenceFactory()
        OplogEntryEvidenceFactory(oplog_entry=entry, evidence=evidence)

        _, zf = self._get_zip_export("recordings,evidence")
        with zf:
            csv_name = self._assert_single_csv_file(zf)
            archive_names = zf.namelist()
            recording_files = [
                name for name in archive_names if name.startswith("recordings/")
            ]
            evidence_files = [
                name for name in archive_names if name.startswith("evidence/")
            ]
            self.assertEqual(len(recording_files), 1)
            self.assertEqual(len(evidence_files), 1)

            expected_recording_name = f"recordings/{entry.id}_{os.path.basename(recording.recording_file.name)}"
            expected_evidence_name = (
                f"evidence/{entry.id}_{os.path.basename(evidence.document.name)}"
            )
            self.assertIn(expected_recording_name, recording_files)
            self.assertIn(expected_evidence_name, evidence_files)

            fieldnames, rows = self._read_zip_csv(zf, csv_name)
            self.assertIn("recordings", fieldnames)
            self.assertIn("evidence", fieldnames)
            self.assertEqual(len(rows), 5)

            row = next(
                row for row in rows if row["entry_identifier"] == entry.entry_identifier
            )
            self.assertEqual(row["recordings"], expected_recording_name)
            self.assertEqual(row["evidence"], expected_evidence_name)

            manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(
                manifest["entries"][str(entry.id)]["recordings"],
                [expected_recording_name],
            )
            self.assertEqual(
                manifest["entries"][str(entry.id)]["evidence"], [expected_evidence_name]
            )

    def test_export_with_duplicate_evidence_filenames_uses_unique_archive_names(self):
        """Evidence files with the same basename should not overwrite each other in the ZIP."""
        entry = self.OplogEntry.objects.filter(oplog_id=self.oplog).first()
        duplicate_filename = f"duplicate_{uuid.uuid4().hex}.txt"
        duplicate_stem = os.path.splitext(duplicate_filename)[0]
        evidence_one = EvidenceFactory(
            document=SimpleUploadedFile(duplicate_filename, b"first")
        )
        evidence_two = EvidenceFactory(
            document=SimpleUploadedFile(duplicate_filename, b"second")
        )
        OplogEntryEvidenceFactory(oplog_entry=entry, evidence=evidence_one)
        OplogEntryEvidenceFactory(oplog_entry=entry, evidence=evidence_two)

        _, zf = self._get_zip_export("evidence")
        with zf:
            csv_name = self._assert_single_csv_file(zf)
            evidence_files = sorted(
                name for name in zf.namelist() if name.startswith("evidence/")
            )
            self.assertEqual(
                evidence_files,
                [
                    f"evidence/{entry.id}_{duplicate_filename}",
                    f"evidence/{entry.id}_{duplicate_stem}_1.txt",
                ],
            )

            fieldnames, rows = self._read_zip_csv(zf, csv_name)
            self.assertIn("evidence", fieldnames)
            row = next(
                row for row in rows if row["entry_identifier"] == entry.entry_identifier
            )
            self.assertEqual(row["evidence"], ", ".join(evidence_files))

            manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(
                manifest["entries"][str(entry.id)]["evidence"], evidence_files
            )


class OplogSanitizeViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogSanitize`."""

    @classmethod
    def setUpTestData(cls):
        cls.log = OplogFactory()
        cls.OplogEntry = OplogEntryFactory._meta.model
        cls.OplogEntryRecording = OplogEntryRecordingFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = MgrFactory(password=PASSWORD)
        cls.admin_user = AdminFactory(password=PASSWORD)
        cls.uri = reverse("oplog:ajax_oplog_sanitize", kwargs={"pk": cls.log.pk})

        oplog_extra_field = ExtraFieldModelFactory(
            model_internal_name="oplog.OplogEntry", model_display_name="Oplog Entries"
        )
        ExtraFieldSpecFactory(
            internal_name="test_field",
            display_name="Test Field",
            type="single_line_text",
            target_model=oplog_extra_field,
        )
        ExtraFieldSpecFactory(
            internal_name="test_field_2",
            display_name="Test Field 2",
            type="single_line_text",
            target_model=oplog_extra_field,
        )

        cls.entry = OplogEntryFactory(oplog_id=cls.log)
        OplogEntryFactory.create_batch(5, oplog_id=cls.log)

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.client_admin = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_admin.login(
                username=self.admin_user.username, password=PASSWORD
            )
        )

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.post(
            self.uri,
            data={"fields": '[{"name": "user_context", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        response_data = response.json()
        self.assertEqual(response_data["result"], "success")
        self.assertEqual(
            response_data["message"], "Successfully sanitized log entries."
        )
        audit = OplogSanitization.objects.get(oplog=self.log)
        self.assertEqual(audit.sanitized_by, self.mgr_user)
        self.assertEqual(
            audit.sanitized_by_name,
            self.mgr_user.get_full_name() or self.mgr_user.username,
        )
        self.assertEqual(
            response_data["sanitization"]["sanitized_by_name"],
            audit.sanitized_by_name,
        )
        self.assertEqual(audit.fields, ["user_context"])
        latest_entry_update = (
            self.OplogEntry.objects.filter(oplog_id=self.log)
            .order_by("-updated_at")[0]
            .updated_at
        )
        self.assertGreaterEqual(audit.sanitized_at, latest_entry_update)

    def test_view_requires_login(self):
        response = self.client.post(
            self.uri,
            data={"fields": '[{"name": "user_context", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 302)

    def test_view_permissions(self):
        response = self.client_auth.post(
            self.uri,
            data={"fields": '[{"name": "user_context", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 403)
        data = {
            "result": "error",
            "message": "Only a manager or admin can choose to sanitize a log.",
        }
        self.assertJSONEqual(force_str(response.content), data)

        response = self.client_mgr.post(
            self.uri,
            data={"fields": '[{"name": "user_context", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("success", force_str(response.content))

        response = self.client_admin.post(
            self.uri,
            data={"fields": '[{"name": "user_context", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("success", force_str(response.content))

    def test_view_with_invalid_fields(self):
        response = self.client_mgr.post(
            self.uri,
            data={"fields": '[{"name": "not_a_field", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "No fields selected for sanitization", force_str(response.content)
        )
        self.assertFalse(OplogSanitization.objects.filter(oplog=self.log).exists())

    def test_view_with_malformed_field_payload_shape(self):
        for fields in ('{"name": "output"}', '[null, {"value": "on"}]'):
            with self.subTest(fields=fields):
                response = self.client_mgr.post(
                    self.uri,
                    data={"fields": fields},
                    **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["result"], "failed")
        self.assertFalse(OplogSanitization.objects.filter(oplog=self.log).exists())

    def test_view_with_empty_fields(self):
        data = {
            "result": "failed",
            "message": "No fields selected for sanitization.",
        }
        response = self.client_mgr.post(
            self.uri,
            data={"fields": "[]"},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(force_str(response.content), data)

        response = self.client_mgr.post(
            self.uri,
            data={"not_fields": '[{"name": "not_a_field", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(force_str(response.content), data)

    def test_field_sanitization_with_extra_field(self):
        """Sanitizing selected fields empties/trims them while leaving unselected fields intact."""
        entries = list(self.OplogEntry.objects.filter(oplog_id=self.log))
        for entry in entries:
            entry.user_context = "some_user"
            entry.command = "some command with spaces"
            entry.source_ip = "10.0.0.1"  # not selected — must be preserved
            # Single assignment so both keys are present before sanitization
            entry.extra_fields = {
                "test_field": "some value",
                "test_field_2": "test value",
            }
            entry.save()

        response = self.client_mgr.post(
            self.uri,
            data={
                "fields": '[{"name": "user_context", "value": "on"}, {"name": "command", "value": "on"}, {"name": "test_field", "value": "on"}]'
            },
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")

        self.entry.refresh_from_db()
        # Selected string field → emptied
        self.assertEqual(self.entry.user_context, "")
        # command → trimmed to first whitespace-delimited token
        self.assertEqual(self.entry.command, "some")
        # Unselected clearable field → unchanged
        self.assertEqual(self.entry.source_ip, "10.0.0.1")
        # Selected extra field → cleared; unselected extra field → preserved
        self.assertEqual(
            self.entry.extra_fields, {"test_field": "", "test_field_2": "test value"}
        )

    def test_field_sanitization_clears_dates_to_null(self):
        self.entry.start_date = timezone.now()
        self.entry.end_date = timezone.now()
        self.entry.save()

        response = self.client_mgr.post(
            self.uri,
            data={
                "fields": '[{"name": "start_date", "value": "on"}, {"name": "end_date", "value": "on"}]'
            },
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        self.entry.refresh_from_db()
        self.assertIsNone(self.entry.start_date)
        self.assertIsNone(self.entry.end_date)

    def test_recording_only_sanitization(self):
        """Selecting only 'recordings' should succeed and delete recordings without requiring any other fields."""

        # Attach a recording to every entry in the log
        entries = list(self.OplogEntry.objects.filter(oplog_id=self.log))
        for entry in entries:
            OplogEntryRecordingFactory(oplog_entry=entry)

        self.assertEqual(
            OplogEntryRecording.objects.filter(oplog_entry__oplog_id=self.log).count(),
            len(entries),
        )

        response = self.client_mgr.post(
            self.uri,
            data={"fields": '[{"name": "recordings", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        self.assertEqual(
            OplogEntryRecording.objects.filter(oplog_entry__oplog_id=self.log).count(),
            0,
        )
        self.assertEqual(
            OplogSanitization.objects.get(oplog=self.log).fields, ["recordings"]
        )

    def test_recording_sanitization_with_fields(self):
        """Selecting 'recordings' alongside regular fields sanitizes both independently."""

        # Give the tracked entry a recording and some field values
        recording = OplogEntryRecordingFactory(oplog_entry=self.entry)
        recording_pk = recording.pk
        self.entry.user_context = "sensitive_user"
        self.entry.save()

        response = self.client_mgr.post(
            self.uri,
            data={
                "fields": '[{"name": "recordings", "value": "on"}, {"name": "user_context", "value": "on"}]'
            },
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        # Recording must be gone
        self.assertFalse(OplogEntryRecording.objects.filter(pk=recording_pk).exists())
        # Field must be cleared
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.user_context, "")
        self.assertEqual(
            OplogSanitization.objects.get(oplog=self.log).fields,
            ["user_context", "recordings"],
        )

    def test_failed_sanitization_preserves_recording_file(self):
        recording = OplogEntryRecordingFactory(oplog_entry=self.entry)
        recording_path = recording.recording_file.path

        with patch(
            "ghostwriter.oplog.views.OplogSanitization.objects.create",
            side_effect=RuntimeError("audit write failed"),
        ):
            response = self.client_mgr.post(
                self.uri,
                data={"fields": '[{"name": "recordings", "value": "on"}]'},
                **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
            )

        self.assertEqual(response.json()["result"], "failed")
        self.assertTrue(OplogEntryRecording.objects.filter(pk=recording.pk).exists())
        self.assertTrue(os.path.exists(recording_path))
        recording.refresh_from_db()
        with self.captureOnCommitCallbacks(execute=True):
            recording.delete()

    def test_recording_sanitization_tolerates_entries_without_recordings(self):
        """Sanitizing recordings on a log where some entries have no recording must not raise an error."""
        # Only one entry has a recording; the rest do not
        recording = OplogEntryRecordingFactory(oplog_entry=self.entry)
        recording_pk = recording.pk

        response = self.client_mgr.post(
            self.uri,
            data={"fields": '[{"name": "recordings", "value": "on"}]'},
            **{"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        self.assertFalse(OplogEntryRecording.objects.filter(pk=recording_pk).exists())


class OplogEvidenceCreateViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogEvidenceCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory(complete=False)
        cls.oplog = OplogFactory(project=cls.project)
        cls.entry = OplogEntryFactory(oplog_id=cls.oplog)
        cls.report = ReportFactory(project=cls.project)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.uri = reverse(
            "oplog:oplog_entry_evidence_upload", kwargs={"pk": cls.entry.pk}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_get_returns_form(self):
        response = self.client_auth.get(
            self.uri, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="oplog-evidence-upload-form"')
        self.assertContains(response, "oplog-evidence-upload-actions")
        self.assertContains(response, "Upload evidence")
        self.assertNotContains(response, "col-md-4")

    def test_get_as_manager(self):
        response = self.client_mgr.get(self.uri, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)

    def test_unauthorized_user_denied(self):
        unassigned = UserFactory(password=PASSWORD)
        client = Client()
        client.login(username=unassigned.username, password=PASSWORD)
        response = client.get(self.uri, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 403)

    def test_post_success(self):
        """Test that a valid POST creates evidence, links it, and tags the entry."""
        evidence_file = SimpleUploadedFile(
            "evidence.txt", b"test content", content_type="text/plain"
        )
        data = {
            "friendly_name": "Test Evidence Upload",
            "caption": "A test caption",
            "description": "A test description",
            "document": evidence_file,
            "report": self.report.pk,
        }
        response = self.client_auth.post(self.uri, data)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["result"], "success")
        self.assertIn("evidence_id", result)
        self.assertTrue(
            OplogEntryEvidence.objects.filter(oplog_entry=self.entry).exists()
        )
        self.entry.refresh_from_db()
        self.assertIn("evidence", list(self.entry.tags.names()))

    def test_post_invalid_form(self):
        """Test that a POST with a missing required field returns a form with errors."""
        evidence_file = SimpleUploadedFile(
            "evidence.txt", b"test content", content_type="text/plain"
        )
        # Missing friendly_name
        data = {
            "caption": "A test caption",
            "document": evidence_file,
            "report": self.report.pk,
        }
        response = self.client_auth.post(self.uri, data)
        # View re-renders the form HTML on failure (not a JSON response)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            OplogEntryEvidence.objects.filter(oplog_entry=self.entry).exists()
        )

    def test_post_unauthorized(self):
        """Test that an unauthenticated POST is redirected to login."""
        evidence_file = SimpleUploadedFile(
            "evidence.txt", b"test content", content_type="text/plain"
        )
        data = {
            "friendly_name": "Unauthorized Evidence",
            "document": evidence_file,
            "report": self.report.pk,
        }
        response = self.client.post(self.uri, data)
        self.assertEqual(response.status_code, 302)


class OplogEntryEvidenceListViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogEntryEvidenceList`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory(complete=False)
        cls.oplog = OplogFactory(project=cls.project)
        cls.entry = OplogEntryFactory(oplog_id=cls.oplog)
        cls.report = ReportFactory(project=cls.project)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.uri = reverse(
            "oplog:oplog_entry_evidence_list", kwargs={"pk": cls.entry.pk}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_empty_list(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["result"], "success")
        self.assertEqual(len(data["evidence"]), 0)

    def test_list_with_evidence(self):
        evidence = EvidenceFactory(report=self.report)
        OplogEntryEvidenceFactory(oplog_entry=self.entry, evidence=evidence)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["result"], "success")
        self.assertEqual(len(data["evidence"]), 1)
        self.assertEqual(data["evidence"][0]["id"], evidence.pk)

    def test_manager_can_view(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["result"], "success")

    def test_unauthorized_user_denied(self):
        unassigned = UserFactory(password=PASSWORD)
        client = Client()
        client.login(username=unassigned.username, password=PASSWORD)
        response = client.get(self.uri)
        self.assertEqual(response.status_code, 403)


class OplogRecordingUploadViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogRecordingUpload`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory(complete=False)
        cls.oplog = OplogFactory(project=cls.project)
        cls.entry = OplogEntryFactory(oplog_id=cls.oplog)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.uri = reverse(
            "oplog:oplog_entry_recording_upload", kwargs={"pk": cls.entry.pk}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def _cast_file(self, name="session.cast"):
        return SimpleUploadedFile(
            name,
            b'{"version": 2, "width": 80, "height": 24}\n[0.5, "o", "test"]\n',
            content_type="application/octet-stream",
        )

    def test_view_requires_login(self):
        """Test that an unauthenticated POST is redirected to login."""
        response = self.client.post(self.uri, {"recording_file": self._cast_file()})
        self.assertEqual(response.status_code, 302)

    def test_unauthorized_user_denied(self):
        """Test that a user without project access is rejected."""
        unassigned = UserFactory(password=PASSWORD)
        client = Client()
        client.login(username=unassigned.username, password=PASSWORD)
        response = client.post(self.uri, {"recording_file": self._cast_file()})
        self.assertEqual(response.status_code, 403)

    def test_no_file_provided(self):
        """Test that a POST without a file returns 400."""
        response = self.client_auth.post(self.uri, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["result"], "error")

    def test_wrong_extension(self):
        """Test that a non-.cast file is rejected with 400."""
        bad_file = SimpleUploadedFile(
            "video.mp4", b"fake data", content_type="video/mp4"
        )
        response = self.client_auth.post(self.uri, {"recording_file": bad_file})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["result"], "error")

    def test_cast_gz_accepted(self):
        """Test that a .cast.gz file is accepted."""
        # Create a gzipped .cast file
        cast_content = (
            b'{"version": 2, "width": 80, "height": 24}\n[0.5, "o", "compressed"]\n'
        )
        gz_file = SimpleUploadedFile(
            "session.cast.gz",
            gzip.compress(cast_content),
            content_type="application/gzip",
        )
        response = self.client_auth.post(self.uri, {"recording_file": gz_file})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["result"], "success")
        self.assertIn("recording_url", data)

    def test_invalid_cast_gz_rejected(self):
        """Malformed .cast.gz files are rejected instead of crashing during parsing."""
        bad_gz_file = SimpleUploadedFile(
            "session.cast.gz",
            b"\x1f\x8b\x08\x00truncated",
            content_type="application/gzip",
        )
        response = self.client_auth.post(self.uri, {"recording_file": bad_gz_file})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["result"], "error")

    @override_settings(GHOSTWRITER_MAX_FILE_SIZE=128)
    def test_gzip_bomb_like_cast_gz_rejected(self):
        """Compressed recordings that expand beyond the playback safety limit are rejected."""
        gz_file = SimpleUploadedFile(
            "session.cast.gz",
            gzip.compress(b"a" * (get_cast_decompressed_bytes() + 1)),
            content_type="application/gzip",
        )
        response = self.client_auth.post(self.uri, {"recording_file": gz_file})

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["message"], CAST_GZIP_TOO_LARGE_UPLOAD_MESSAGE)

    def test_upload_success(self):
        """Test that a valid .cast file is accepted, saved, and tags the entry."""
        response = self.client_auth.post(
            self.uri, {"recording_file": self._cast_file()}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["result"], "success")
        self.assertIn("recording_url", data)
        self.assertTrue(
            OplogEntryRecording.objects.filter(oplog_entry=self.entry).exists()
        )
        self.entry.refresh_from_db()
        self.assertIn("recording", list(self.entry.tags.names()))

    def test_upload_replaces_existing(self):
        """Test that uploading a second file replaces the first, keeping exactly one recording."""
        self.client_auth.post(
            self.uri, {"recording_file": self._cast_file("first.cast")}
        )
        response = self.client_auth.post(
            self.uri, {"recording_file": self._cast_file("second.cast")}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            OplogEntryRecording.objects.filter(oplog_entry=self.entry).count(), 1
        )
        self.entry.refresh_from_db()
        self.assertIn("recording", list(self.entry.tags.names()))

    def test_failed_replacement_preserves_existing_recording(self):
        """A failed replacement must not remove the existing recording."""
        self.client_auth.post(
            self.uri, {"recording_file": self._cast_file("first.cast")}
        )
        original_recording = OplogEntryRecording.objects.get(oplog_entry=self.entry)
        original_name = original_recording.recording_file.name

        with patch(
            "ghostwriter.oplog.views.OplogEntryRecording.save",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                self.client_auth.post(
                    self.uri, {"recording_file": self._cast_file("second.cast")}
                )

        preserved_recording = OplogEntryRecording.objects.get(oplog_entry=self.entry)
        self.assertEqual(preserved_recording.pk, original_recording.pk)
        self.assertEqual(preserved_recording.recording_file.name, original_name)

    def test_manager_access(self):
        """Test that a manager can upload a recording without a project assignment."""
        response = self.client_mgr.post(
            self.uri, {"recording_file": self._cast_file("mgr.cast")}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        self.entry.refresh_from_db()
        self.assertIn("recording", list(self.entry.tags.names()))

    def test_upload_populates_recording_text(self):
        """recording_text is populated from the cast file's 'o' event data on upload."""
        response = self.client_auth.post(
            self.uri, {"recording_file": self._cast_file()}
        )
        self.assertEqual(response.status_code, 200)
        recording = OplogEntryRecording.objects.get(oplog_entry=self.entry)
        # _cast_file() contains [0.5, "o", "test"]
        self.assertIn("test", recording.recording_text)

    def test_upload_with_nul_event_text_succeeds(self):
        """NULs in cast events are removed before saving searchable text."""
        cast_file = SimpleUploadedFile(
            "nul.cast",
            b'{"version": 2, "width": 80, "height": 24}\n'
            b'[0.5, "o", "before\\u0000after"]\n',
            content_type="application/octet-stream",
        )

        response = self.client_auth.post(self.uri, {"recording_file": cast_file})

        self.assertEqual(response.status_code, 200)
        recording = OplogEntryRecording.objects.get(oplog_entry=self.entry)
        self.assertEqual(recording.recording_text, "beforeafter")

    def test_upload_v3_file_accepted_and_text_extracted(self):
        """A v3 format file is accepted and both 'o' and 'i' events populate recording_text."""
        v3_data = (
            b'{"version": 3, "term": {"cols": 80, "rows": 24}}\n'
            b'[0.5, "o", "v3 command output"]\n'
            b'[1.0, "i", "user input"]\n'
        )
        v3_file = SimpleUploadedFile(
            "v3session.cast", v3_data, content_type="application/octet-stream"
        )
        response = self.client_auth.post(self.uri, {"recording_file": v3_file})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        recording = OplogEntryRecording.objects.get(oplog_entry=self.entry)
        self.assertIn("v3 command output", recording.recording_text)
        self.assertIn("user input", recording.recording_text)

    def test_upload_parse_warning_in_response(self):
        """A file with an unsupported version still uploads but the response includes a 'warning' key."""
        bad_version = SimpleUploadedFile(
            "bad.cast",
            b'{"version": 99, "width": 80}\n[0.5, "o", "text"]\n',
            content_type="application/octet-stream",
        )
        response = self.client_auth.post(self.uri, {"recording_file": bad_version})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["result"], "success")
        self.assertIn("warning", data)

    @override_settings(GHOSTWRITER_MAX_FILE_SIZE=16)
    def test_upload_large_file_rejected(self):
        """Recordings larger than the configured file-size cap are rejected."""
        large_file = SimpleUploadedFile(
            "large.cast",
            b"a" * (get_cast_parse_input_bytes() + 1),
            content_type="application/octet-stream",
        )

        response = self.client_auth.post(self.uri, {"recording_file": large_file})

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["result"], "error")


class OplogRecordingDeleteViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogRecordingDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory(complete=False)
        cls.oplog = OplogFactory(project=cls.project)
        cls.entry = OplogEntryFactory(oplog_id=cls.oplog)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.uri = reverse(
            "oplog:oplog_entry_recording_delete", kwargs={"pk": cls.entry.pk}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_view_requires_login(self):
        """Test that an unauthenticated POST is redirected to login."""
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_unauthorized_user_denied(self):
        """Test that a user without project access is rejected."""
        unassigned = UserFactory(password=PASSWORD)
        client = Client()
        client.login(username=unassigned.username, password=PASSWORD)
        response = client.post(self.uri)
        self.assertEqual(response.status_code, 403)

    def test_delete_no_recording(self):
        """Test that deleting when no recording exists returns 404."""
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["result"], "error")

    def test_delete_success(self):
        """Test that deleting an existing recording succeeds and removes the tag."""
        recording = OplogEntryRecordingFactory(oplog_entry=self.entry)
        # Confirm tag was added by the post_save signal
        self.entry.refresh_from_db()
        self.assertIn("recording", list(self.entry.tags.names()))

        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        self.assertFalse(OplogEntryRecording.objects.filter(pk=recording.pk).exists())
        self.entry.refresh_from_db()
        self.assertNotIn("recording", list(self.entry.tags.names()))

    def test_delete_as_manager(self):
        """Test that a manager can delete a recording without a project assignment."""
        OplogEntryRecordingFactory(oplog_entry=self.entry)
        response = self.client_mgr.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "success")
        self.assertFalse(
            OplogEntryRecording.objects.filter(oplog_entry=self.entry).exists()
        )


class OplogRecordingDownloadViewTests(TestCase):
    """Collection of tests for :view:`oplog.OplogRecordingDownload`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory(complete=False)
        cls.oplog = OplogFactory(project=cls.project)
        cls.entry = OplogEntryFactory(oplog_id=cls.oplog)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.recording = OplogEntryRecordingFactory(oplog_entry=cls.entry)
        cls.uri = reverse(
            "oplog:oplog_entry_recording_download", kwargs={"pk": cls.recording.pk}
        )

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(
            self.client_auth.login(username=self.user.username, password=PASSWORD)
        )
        self.assertTrue(
            self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD)
        )

    def test_view_requires_login(self):
        """Test that an unauthenticated GET is redirected to login."""
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_unauthorized_user_denied(self):
        """Test that a user without project access is rejected."""
        unassigned = UserFactory(password=PASSWORD)
        client = Client()
        client.login(username=unassigned.username, password=PASSWORD)
        response = client.get(self.uri)
        self.assertEqual(response.status_code, 403)

    def test_download_file_not_found(self):
        """Test that a 404 is returned when the physical file is missing."""
        entry = OplogEntryFactory(oplog_id=self.oplog)
        recording = OplogEntryRecordingFactory(oplog_entry=entry)
        file_path = recording.recording_file.path
        if os.path.exists(file_path):
            os.remove(file_path)
        uri = reverse(
            "oplog:oplog_entry_recording_download", kwargs={"pk": recording.pk}
        )
        response = self.client_auth.get(uri)
        self.assertEqual(response.status_code, 404)

    def test_download_success(self):
        """Test that a GET returns the file as an attachment."""
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.get("Content-Disposition", ""))

    def test_download_inline(self):
        """Test that ?view=1 returns the file inline with the CSP header set."""
        response = self.client_auth.get(self.uri + "?view=1")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("attachment", response.get("Content-Disposition", ""))
        self.assertIn("Content-Security-Policy", response)

    def test_download_as_manager(self):
        """Test that a manager can download the recording without a project assignment."""
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_download_gzipped_file(self):
        """Test that a .cast.gz file is served with Content-Encoding: gzip header."""
        # Create a new entry with a gzipped recording
        entry = OplogEntryFactory(oplog_id=self.oplog)
        cast_content = (
            b'{"version": 2, "width": 80, "height": 24}\n[0.5, "o", "test"]\n'
        )
        gz_file = SimpleUploadedFile(
            "session.cast.gz",
            gzip.compress(cast_content),
            content_type="application/gzip",
        )
        recording = OplogEntryRecording(oplog_entry=entry, uploaded_by=self.user)
        recording.recording_file = gz_file
        recording.save()

        uri = reverse(
            "oplog:oplog_entry_recording_download", kwargs={"pk": recording.pk}
        )
        response = self.client_auth.get(uri + "?view=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get("Content-Encoding"), "gzip")
