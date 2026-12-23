# Standard Libraries
import json
import logging
import re
from datetime import date, timedelta
from unittest.mock import patch
from uuid import uuid4

# Django Imports
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.formats import date_format

# 3rd Party Libraries
from bs4 import BeautifulSoup
from django_q.models import Failure, Task
from tablib import Dataset

# Ghostwriter Libraries
from ghostwriter.factories import (
    AuxServerAddressFactory,
    ClientFactory,
    ClientInviteFactory,
    CloudServicesConfigurationFactory,
    DomainFactory,
    DomainNoteFactory,
    DomainServerConnectionFactory,
    ActivityTypeFactory,
    DomainStatusFactory,
    ExtraFieldModelFactory,
    ExtraFieldSpecFactory,
    HealthStatusFactory,
    HistoryFactory,
    NamecheapConfigurationFactory,
    ProjectAssignmentFactory,
    ProjectFactory,
    ProjectInviteFactory,
    ServerHistoryFactory,
    ServerNoteFactory,
    ServerRoleFactory,
    ServerStatusFactory,
    StaticServerFactory,
    TransientServerFactory,
    UserFactory,
    VirusTotalConfigurationFactory,
)
from ghostwriter.shepherd.forms import DomainForm
from ghostwriter.shepherd.forms_server import TransientServerForm
from ghostwriter.shepherd.models import Domain, History
from ghostwriter.shepherd.resources import DomainResource

logging.disable(logging.CRITICAL)

PASSWORD = "SuperNaturalReporting!"


class IndexViewTests(TestCase):
    """Collection of tests for :view:`shepherd.index`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("shepherd:index")
        cls.redirect_uri = reverse("home:dashboard")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.post(self.uri)
        self.assertRedirects(response, self.redirect_uri)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)


# Tests related to :model:`shepherd.Domain`


class UpdateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.update`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("shepherd:update")
        cls.vt_config = VirusTotalConfigurationFactory(enable=True)
        cls.cloud_config = CloudServicesConfigurationFactory(enable=True)
        cls.namecheap_config = NamecheapConfigurationFactory(enable=True)

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/update.html")

    def test_view_uses_operational_task_cards(self):
        response = self.client_auth.get(self.uri)

        self.assertContains(response, 'class="operations-task-card"', count=4)
        self.assertContains(response, "Start DNS Update")
        self.assertContains(response, "Pull Domains")
        self.assertContains(response, "Start Health Update")
        self.assertContains(response, "Start Cloud Review")
        self.assertNotContains(response, 'class="container pb-2"')

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("total_domains", response.context)
        self.assertIn("update_time", response.context)
        self.assertIn("enable_vt", response.context)
        self.assertIn("sleep_time", response.context)
        self.assertIn("cat_last_update_requested", response.context)
        self.assertIn("cat_last_update_completed", response.context)
        self.assertIn("cat_last_update_time", response.context)
        self.assertIn("cat_last_result", response.context)
        self.assertIn("dns_last_update_requested", response.context)
        self.assertIn("dns_last_update_completed", response.context)
        self.assertIn("dns_last_update_time", response.context)
        self.assertIn("dns_last_result", response.context)
        self.assertIn("enable_namecheap", response.context)
        self.assertIn("namecheap_last_update_requested", response.context)
        self.assertIn("namecheap_last_update_completed", response.context)
        self.assertIn("namecheap_last_update_time", response.context)
        self.assertIn("namecheap_last_result", response.context)
        self.assertIn("enable_cloud_monitor", response.context)
        self.assertIn("cloud_last_update_requested", response.context)
        self.assertIn("cloud_last_update_completed", response.context)
        self.assertIn("cloud_last_update_time", response.context)
        self.assertIn("cloud_last_result", response.context)

    def test_view_displays_failed_domain_health_task(self):
        error_message = "VirusTotal rejected the API request (HTTP 401)."
        task = Task.objects.create(
            id=uuid4().hex,
            name="failed-domain-health-update",
            func="ghostwriter.shepherd.tasks.check_domains",
            hook="",
            args=(),
            kwargs={},
            result=f"{error_message} : Traceback (most recent call last):\\nSensitive details",
            group="Domain Updates",
            started=timezone.now(),
            stopped=timezone.now(),
            success=False,
        )

        self.assertTrue(Failure.objects.filter(pk=task.pk).exists())
        self.assertIn("Traceback", Failure.objects.get(pk=task.pk).result)

        response = self.client_auth.get(self.uri)

        self.assertContains(response, "Failed")
        self.assertContains(response, error_message)
        self.assertNotContains(response, "Traceback")
        self.assertNotContains(response, "Sensitive details")

    def test_view_with_zero_sleep_time(self):
        self.vt_config.sleep_time = 0
        self.vt_config.save()
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_with_post_request(self):
        response = self.client_auth.post(self.uri)
        expected_url = reverse("shepherd:update")
        self.assertRedirects(
            response,
            expected_url,
            status_code=302,
            target_status_code=200,
            msg_prefix="",
            fetch_redirect_response=True,
        )


class DomainOverwatchViewTests(TestCase):
    """Collection of tests for :view:`shepherd.AjaxDomainOverwatch`."""

    @classmethod
    def setUpTestData(cls):
        cls.client_org = ClientFactory()
        cls.domain = DomainFactory()
        cls.unused_domain = DomainFactory()
        cls.checkout = HistoryFactory(project__client=cls.client_org, domain=cls.domain)
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("shepherd:ajax_domain_overwatch")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        parameters = {"client": self.client_org.pk, "domain": self.domain.pk}
        response = self.client_auth.get(self.uri, parameters)
        self.assertEqual(response.status_code, 403)

    def test_overwatch_warning_positive(self):
        parameters = {"client": self.client_org.pk, "domain": self.domain.pk}
        response = self.client_mgr.get(self.uri, parameters)

        self.assertEqual(response.status_code, 200)
        data = {
            "result": "warning",
            "message": "Domain has been used with this client in the past!",
        }
        self.assertJSONEqual(force_str(response.content), data)

    def test_overwatch_warning_negative(self):
        parameters = {"client": self.client_org.pk, "domain": self.unused_domain.pk}
        response = self.client_mgr.get(self.uri, parameters)
        self.assertEqual(response.status_code, 200)
        data = {"result": "success", "message": ""}
        self.assertJSONEqual(force_str(response.content), data)

    def test_missing_values(self):
        parameters = {"domain": self.unused_domain.pk}
        response = self.client_mgr.get(self.uri, parameters)
        self.assertEqual(response.status_code, 400)
        data = {"result": "error", "message": "Bad request"}
        self.assertJSONEqual(force_str(response.content), data)


class DomainListViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainListView`."""

    @classmethod
    def setUpTestData(cls):
        Domain = DomainFactory._meta.model
        Domain.objects.all().delete()

        DomainStatus = DomainStatusFactory._meta.model
        DomainStatus.objects.all().delete()

        available_status = DomainStatusFactory(domain_status="Available", id=1)
        unavailable_status = DomainStatusFactory(domain_status="Unavailable", id=2)
        cls.user = UserFactory(password=PASSWORD)
        DomainFactory(name="specterops.io", categorization={"vendor": "business"}, domain_status=available_status)
        DomainFactory(name="ghostwriter.wiki", categorization={"vendor": "media"}, domain_status=available_status)
        DomainFactory(name="specterpops.com", categorization={"vendor": "malicious"}, domain_status=available_status)
        cls.checked_out_domain = DomainFactory(
            name="unavailable.com",
            categorization={"vendor": "uncategorized"},
            domain_status=unavailable_status,
        )
        DomainFactory(
            name="expired.com",
            categorization={"vendor": "uncategorized"},
            domain_status=available_status,
            expiration=timezone.now() - timedelta(days=1),
            expired=True,
            auto_renew=False,
        )
        cls.older_checkout_project = ProjectFactory(
            end_date=timezone.now().date() + timedelta(days=30)
        )
        ProjectAssignmentFactory(project=cls.older_checkout_project, operator=cls.user)
        HistoryFactory(
            domain=cls.checked_out_domain,
            client=cls.older_checkout_project.client,
            project=cls.older_checkout_project,
            operator=cls.user,
            start_date=timezone.now().date() - timedelta(days=14),
            end_date=cls.older_checkout_project.end_date,
        )
        cls.checked_out_project = ProjectFactory(end_date=timezone.now().date() + timedelta(days=14))
        ProjectAssignmentFactory(project=cls.checked_out_project, operator=cls.user)
        HistoryFactory(
            domain=cls.checked_out_domain,
            client=cls.checked_out_project.client,
            project=cls.checked_out_project,
            operator=cls.user,
            start_date=timezone.now().date() - timedelta(days=2),
            end_date=cls.checked_out_project.end_date,
        )
        cls.uri = reverse("shepherd:domains")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/domain_list.html")

    def test_empty_tag_cells_do_not_show_none(self):
        response = self.client_auth.get(self.uri)

        self.assertNotContains(response, '<span class="text-muted">None</span>')

    def test_domain_library_uses_shared_library_layout(self):
        response = self.client_auth.get(self.uri)

        self.assertContains(response, 'class="library-page domain-library-page d-grid gap-4"')
        self.assertContains(response, '<h2>Domain Library</h2>')
        self.assertContains(response, 'class="filter-form library-filters domain-library-filters"')
        self.assertContains(response, 'class="library-results domain-library-results"')
        self.assertContains(response, "library-table library-table-wide")
        self.assertContains(response, 'data-internal-name="health">Health</th>')
        self.assertContains(response, "library-tag library-tag-success")
        self.assertContains(response, 'class="column-picker-toggle collapsed"')
        self.assertContains(response, 'data-internal-name="categorization">Categorization</th>')
        self.assertContains(response, 'data-1p-ignore="true"', count=2)
        self.assertNotContains(response, "btn btn-info col-2")
        self.assertNotContains(response, 'id="domain-library-results-title"')
        self.assertNotContains(response, "Filter Expired")
        self.assertNotContains(response, "library-filter-boolean")
        self.assertNotContains(response, 'data-internal-name="expiry"')
        self.assertNotContains(response, 'data-internal-name="note"')
        self.assertContains(response, "5: {sorter: 'sugar'}")

    def test_checked_out_status_uses_slate_badge_and_age_is_plain_text(self):
        response = self.client_auth.get(self.uri, {"domain_status": self.checked_out_domain.domain_status_id})
        self.assertEqual(response.status_code, 200)
        page = BeautifulSoup(response.content, "html.parser")
        status = page.select_one('td[data-label="Status"] .library-tag-slate')
        self.assertEqual(status.get_text(strip=True), "Checked Out")
        self.assertEqual(page.select_one('th[data-internal-name="age"]').get_text(strip=True), "Age")
        age = page.select_one('td[data-label="Age"]')
        self.assertEqual(age.get_text(strip=True), self.checked_out_domain.get_domain_age_display())
        self.assertIsNone(age.find())

    def test_locked_checkout_displays_both_badges(self):
        domain = self.checked_out_domain
        Domain.objects.filter(pk=domain.pk).update(registrar_locked=True)
        for url, query, selector in (
            (self.uri, {"domain": domain.name}, 'td[data-label="Status"]'),
            (domain.get_absolute_url(), {}, "#health"),
        ):
            with self.subTest(url=url):
                response = self.client_auth.get(url, query)
                cell = BeautifulSoup(response.content, "html.parser").select_one(selector)
                self.assertEqual(cell.select_one(".library-tag-slate").get_text(strip=True), "Checked Out")
                self.assertEqual(cell.select_one(".fa-lock").parent.get_text(strip=True), "Locked")

    def test_expiration_column_is_visible_by_default_and_highlights_dates(self):
        today = date.today()
        available_status = DomainStatusFactory._meta.model.objects.get(domain_status="Available")
        for days_until_expiration, auto_renew, badge, label in (
            (-1, False, "library-tag-danger", "Expired"),
            (-1, True, "library-tag-danger", "Expired"),
            (30, False, "library-tag-warning", "Expiring soon"),
            (31, False, "library-tag-neutral", None),
            (7, True, "library-tag-neutral", None),
        ):
            with self.subTest(days_until_expiration=days_until_expiration, auto_renew=auto_renew):
                expiration = today + timedelta(days=days_until_expiration)
                domain = DomainFactory(expiration=expiration, auto_renew=auto_renew, domain_status=available_status)
                response = self.client_auth.get(self.uri, {"domain": domain.name, "exclude_expired": "false"})
                self.assertEqual(response.status_code, 200)
                page = BeautifulSoup(response.content, "html.parser")
                header = page.select_one('th[data-internal-name="expiration"]')
                self.assertFalse(header.has_attr("data-hide-default"))
                purchase_date = page.select_one('td[data-label="Purchase Date"] time.library-tag-neutral')
                self.assertEqual(purchase_date["datetime"], domain.creation.isoformat())
                displayed_date = page.select_one('td[data-label="Expiration Date"] time')
                self.assertEqual(displayed_date["datetime"], expiration.isoformat())
                self.assertEqual(displayed_date.get_text(strip=True), date_format(expiration, "DATE_FORMAT"))
                self.assertIn("library-tag-date", displayed_date["class"])
                self.assertIn(badge, displayed_date["class"])
                if label:
                    self.assertEqual(displayed_date.find("i")["aria-label"], label)
                else:
                    self.assertIsNone(displayed_date.find("i"))

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("filter", response.context)
        self.assertIn("autocomplete", response.context)

    def test_autocomplete_serializes_user_controlled_values_as_json(self):
        category_payload = "'+(function(){window.domainCategoryXss=true})()+'</script>"
        domain = DomainFactory._meta.model.objects.first()
        DomainFactory._meta.model.objects.filter(pk=domain.pk).update(
            categorization={"source": category_payload},
        )

        response = self.client_auth.get(self.uri)
        content = force_str(response.content)
        match = re.search(
            r'<script id="domain-autocomplete-data" type="application/json">(.*?)</script>',
            content,
            re.DOTALL,
        )

        self.assertIsNotNone(match)
        autocomplete = json.loads(match.group(1))
        self.assertIn(domain.name, autocomplete)
        self.assertIn(category_payload.lower(), autocomplete)
        self.assertNotIn("</script>", match.group(1))
        self.assertIn(r"\u003C/script\u003E", match.group(1))

    def test_autocomplete_includes_legacy_category_lists(self):
        self.checked_out_domain.categorization = {
            "Legacy vendor": ["Technology", "News, Reference"],
            "Other vendor": "Education",
        }
        self.checked_out_domain.save(update_fields=["categorization"])

        response = self.client_auth.get(self.uri)

        autocomplete = response.context["autocomplete"]
        for label in ("technology", "news", "reference", "education"):
            self.assertIn(label, autocomplete)

    def test_tag_autocomplete_is_scoped_to_domains(self):
        domain = DomainFactory._meta.model.objects.first()
        domain.tags.add("domain-only-tag")
        unrelated_project = ProjectFactory()
        unrelated_project.tags.add("project-only-tag")

        response = self.client_auth.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertIn("domain-only-tag", response.context["tag_autocomplete_data"])
        self.assertNotIn("project-only-tag", response.context["tag_autocomplete_data"])

    def test_domain_filtering(self):
        # Filter defaults to only showing available domains (id 1), so we should only see 3
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 3)

        # Explicit searches hide expired registrations by default.
        response = self.client_auth.get(f"{self.uri}?domain=")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 4)

        response = self.client_auth.get(f"{self.uri}?domain_status=1&exclude_expired=false")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 4)
        self.assertContains(response, "expired.com")

        response = self.client_auth.get(f"{self.uri}?domain_status=1&exclude_expired=false&exclude_expired=on")
        self.assertEqual(len(response.context["filter"].qs), 3)
        self.assertFalse(response.context["filter"].qs.filter(name="expired.com").exists())

        response = self.client_auth.get(f"{self.uri}?domain=spec")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 2)

        response = self.client_auth.get(f"{self.uri}?domain=mal")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 1)

    def test_domain_search_matches_partial_unicode_and_punycode(self):
        available = DomainStatusFactory._meta.model.objects.get(domain_status="Available")
        domain = DomainFactory(name="xn--bcher-kva.example", domain_status=available)

        for term in ("büche", "BÜCHE", "bu\u0308che", "xn--bcher"):
            with self.subTest(term=term):
                response = self.client_auth.get(self.uri, {"domain": term})

                self.assertEqual(list(response.context["filter"].qs.values_list("pk", flat=True)), [domain.pk])
                self.assertContains(
                    response,
                    '<span data-bs-toggle="tooltip" title="xn--bcher-kva.example">bücher.example</span>',
                    html=True,
                )
                suggestions = response.context["autocomplete"]
                self.assertEqual(suggestions.count("bücher.example"), 1)
                self.assertNotIn("xn--bcher-kva.example", suggestions)

    def test_view_handles_list_category_values(self):
        DomainStatus = DomainStatusFactory._meta.model
        available_status = DomainStatus.objects.get(domain_status="Available")
        DomainFactory(
            name="category-list.com",
            categorization={"source": "demo", "categories": ["business", "technology"]},
            domain_status=available_status,
            expired=False,
        )

        response = self.client_auth.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<span class="library-tag library-tag-neutral mb-1">Business</span>',
        )
        self.assertContains(
            response,
            '<span class="library-tag library-tag-neutral mb-1">Technology</span>',
        )

    def test_view_labels_missing_categorization(self):
        domain = DomainFactory._meta.model.objects.first()
        domain.categorization = None
        domain.save(update_fields=["categorization"])

        response = self.client_auth.get(self.uri)

        self.assertContains(
            response,
            '<span class="text-body-secondary">Not categorized</span>',
        )

    def test_view_escapes_category_tags(self):
        category_payload = "<script>window.domainCategoryXss=true</script>"
        domain = DomainFactory._meta.model.objects.first()
        domain.categorization = {"source": category_payload}
        domain.save(update_fields=["categorization"])

        response = self.client_auth.get(self.uri)

        self.assertNotContains(response, category_payload)

    def test_checked_out_domain_shows_accessible_project_end_date(self):
        response = self.client_auth.get(f"{self.uri}?domain_status=2")

        self.assertContains(response, "Project ends")
        page = BeautifulSoup(response.content, "html.parser")
        project_end = page.select_one('td[data-label="Status"] time.library-tag-neutral')
        self.assertEqual(project_end["datetime"], self.checked_out_project.end_date.isoformat())
        self.assertContains(
            response,
            date_format(self.checked_out_project.end_date, "DATE_FORMAT"),
        )

    def test_checked_out_domain_uses_most_recent_checkout(self):
        unavailable_status = DomainStatusFactory._meta.model.objects.get(domain_status="Unavailable")
        domain = DomainFactory(name="rechecked-out.example", domain_status=unavailable_status)
        older_project = ProjectFactory(
            start_date=timezone.now().date() + timedelta(days=14),
            end_date=timezone.now().date() + timedelta(days=60),
        )
        current_project = ProjectFactory(
            start_date=timezone.now().date() - timedelta(days=14),
            end_date=timezone.now().date() + timedelta(days=45),
        )
        ProjectAssignmentFactory(project=older_project, operator=self.user)
        ProjectAssignmentFactory(project=current_project, operator=self.user)
        HistoryFactory(
            domain=domain,
            client=older_project.client,
            project=older_project,
            operator=self.user,
            start_date=older_project.start_date,
            end_date=older_project.end_date,
        )
        HistoryFactory(
            domain=domain,
            client=current_project.client,
            project=current_project,
            operator=self.user,
            start_date=current_project.start_date,
            end_date=current_project.end_date,
        )

        response = self.client_auth.get(f"{self.uri}?domain_status=2")

        self.assertContains(
            response,
            date_format(current_project.end_date, "DATE_FORMAT"),
        )
        self.assertNotContains(
            response,
            date_format(older_project.end_date, "DATE_FORMAT"),
        )

    def test_checked_out_domain_hides_inaccessible_project_end_date(self):
        user = UserFactory(password=PASSWORD)
        ProjectAssignmentFactory(project=self.older_checkout_project, operator=user)
        client = Client()
        self.assertTrue(client.login(username=user.username, password=PASSWORD))

        response = client.get(f"{self.uri}?domain_status=2")

        self.assertNotContains(response, "Project ends")

    def test_checked_out_domain_hides_completed_project_end_date(self):
        unavailable_status = DomainStatusFactory._meta.model.objects.get(domain_status="Unavailable")
        completed_project = ProjectFactory(end_date=timezone.now().date() - timedelta(days=1))
        ProjectAssignmentFactory(project=completed_project, operator=self.user)
        completed_domain = DomainFactory(
            name="completed-checkout.example",
            domain_status=unavailable_status,
        )
        HistoryFactory(
            domain=completed_domain,
            client=completed_project.client,
            project=completed_project,
            operator=self.user,
            start_date=timezone.now().date() - timedelta(days=7),
            end_date=completed_project.end_date,
        )

        response = self.client_auth.get(f"{self.uri}?domain_status=2")

        self.assertNotContains(
            response,
            date_format(completed_project.end_date, "DATE_FORMAT"),
        )

    def test_view_all_domains_includes_checked_out_domains(self):
        DomainFactory._meta.model.objects.exclude(pk=self.checked_out_domain.pk).delete()

        response = self.client_auth.get(self.uri)
        self.assertContains(response, "No matching domains")
        page = BeautifulSoup(response.content, "html.parser")
        action = page.find("a", string="View all domains")
        self.assertIsNotNone(action)

        response = self.client_auth.get(action["href"])
        self.assertContains(response, self.checked_out_domain.name)
        self.assertNotContains(response, "No matching domains")

    def test_empty_library_and_empty_filter_have_distinct_messages(self):
        DomainFactory._meta.model.objects.exclude(pk=self.checked_out_domain.pk).delete()

        response = self.client_auth.get(self.uri)

        self.assertContains(response, "No matching domains")
        self.assertNotContains(response, "No domains yet")

        DomainFactory._meta.model.objects.all().delete()

        response = self.client_auth.get(self.uri)

        self.assertContains(response, "No domains yet")
        self.assertNotContains(response, "No matching domains")

        available_status = DomainStatusFactory._meta.model.objects.get(pk=1)
        DomainFactory(name="available.example", domain_status=available_status)
        response = self.client_auth.get(f"{self.uri}?domain=does-not-match")

        self.assertContains(response, "No matching domains")
        self.assertNotContains(response, "No domains yet")


class DomainDetailViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainDetailView`."""

    def test_domain_heading_displays_unicode(self):
        domain = DomainFactory(name="xn--bcher-kva.example")
        response = self.client_auth.get(domain.get_absolute_url())

        self.assertContains(
            response,
            '<h2 data-bs-toggle="tooltip" title="xn--bcher-kva.example">bücher.example</h2>',
            html=True,
        )
        domain.refresh_from_db()
        self.assertEqual(domain.name, "xn--bcher-kva.example")

    @classmethod
    def setUpTestData(cls):
        cls.domain = DomainFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.extra_field_model = ExtraFieldModelFactory(
            model_internal_name="shepherd.Domain",
            model_display_name="Domains",
        )
        cls.extra_field = ExtraFieldSpecFactory(
            internal_name="operator_context",
            display_name="Operator Context",
            type="single_line_text",
            target_model=cls.extra_field_model,
        )
        cls.domain.extra_fields = {"operator_context": "Domain extra field value"}
        cls.domain.save(update_fields=["extra_fields"])

        cls.uri = reverse("shepherd:domain_detail", kwargs={"pk": cls.domain.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/domain_detail.html")
        self.assertContains(response, 'class="infrastructure-detail-page"')
        self.assertContains(response, 'id="domain-actions-button"')
        self.assertContains(response, 'id="domain-details-heading"')
        self.assertContains(response, 'id="domain-history-heading"')
        self.assertContains(response, 'id="domain-notes-heading"')
        self.assertContains(response, 'id="domain-dns-heading"')
        self.assertContains(response, 'id="domain-health-heading"')
        self.assertContains(response, 'id="domain-extra-fields-heading"')
        self.assertContains(response, 'class="detail-layout"')
        self.assertContains(response, "data-table-frame")
        self.assertContains(response, "Refresh DNS Records")
        self.assertContains(response, "No project history yet")
        self.assertContains(response, "No notes yet")
        self.assertNotContains(response, "This domain has no history.")
        self.assertNotContains(response, "There are no notes for this domain.")
        self.assertNotContains(response, 'onclick="openModal(')
        self.assertNotContains(response, "table-striped")
        self.assertContains(response, "client-extra-fields-grid infrastructure-extra-fields-grid")
        self.assertContains(response, "Template reference")
        self.assertContains(response, "domain.extra_fields.operator_context")
        self.assertContains(response, "Edit Extra Fields")
        self.assertContains(response, '<span class="tab-count-badge">1</span>')
        self.assertContains(
            response,
            reverse("shepherd:domain_note_add", kwargs={"pk": self.domain.pk}),
        )
        self.assertNotContains(response, 'class="dropdown-menu-btn"')

    def test_virustotal_tags_are_shown_as_neutral_tags(self):
        self.domain.virustotal_tags = ["dga", "newly-registered", "<em>example</em>"]
        self.domain.save(update_fields=["virustotal_tags"])

        response = self.client_auth.get(self.uri)
        page = BeautifulSoup(response.content, "html.parser")

        help_button = page.select_one('#health dt button[data-bs-toggle="tooltip"]')
        self.assertIsNotNone(help_button)
        tags = help_button.find_parent(class_="detail-field").select("dd .library-tag-neutral")
        self.assertEqual(help_button["aria-label"], "About VirusTotal tags")
        self.assertEqual(help_button.parent.get_text(strip=True), "VirusTotal tags")
        self.assertIn("Use them as context when making operational security decisions.", help_button["title"])
        self.assertEqual([tag.get_text(strip=True) for tag in tags], self.domain.virustotal_tags)
        self.assertContains(response, "&lt;em&gt;example&lt;/em&gt;")
        self.assertNotContains(response, "<em>example</em>")

    def test_automatic_burn_source_and_recovery_are_visible(self):
        configuration = VirusTotalConfigurationFactory(enable=True)
        self.domain.health_status = HealthStatusFactory(health_status="Burned")
        reason = "Vendor has assigned the domain an undesirable category: Phishing."
        self.domain.burned_explanation = reason
        self.domain.virustotal_burned = True
        self.domain.virustotal_recovery = True
        self.domain.save(update_fields=["health_status", "burned_explanation", "virustotal_burned", "virustotal_recovery"])

        response = self.client_auth.get(self.uri)
        panel = BeautifulSoup(response.content, "html.parser").select_one('[aria-labelledby="domain-burned-heading"]')
        self.assertEqual(panel.select_one(".library-tag").get_text(strip=True), "VirusTotal")
        self.assertIn("A clean VirusTotal recheck can restore this domain to Healthy.", panel.get_text(" ", strip=True))
        self.assertIn(reason, panel.get_text(" ", strip=True))

        self.domain.registrar_locked = True
        self.domain.save(update_fields=["registrar_locked"])
        response = self.client_auth.get(self.uri)
        self.assertContains(response, "A clean VirusTotal recheck can restore this domain to Healthy.")

        configuration.enable = False
        configuration.save(update_fields=["enable"])
        response = self.client_auth.get(self.uri)
        self.assertContains(response, "Automatic recovery is unavailable while VirusTotal is disabled.")

    def test_burn_without_automatic_source_shows_manual_review(self):
        self.domain.health_status = HealthStatusFactory(health_status="Burned")
        self.domain.burned_explanation = "Operator confirmed exposure."
        self.domain.save(update_fields=["health_status", "burned_explanation"])

        response = self.client_auth.get(self.uri)
        panel = BeautifulSoup(response.content, "html.parser").select_one('[aria-labelledby="domain-burned-heading"]')
        self.assertEqual(panel.select_one(".library-tag").get_text(strip=True), "Operator or other source")
        self.assertIn("An operator must review and clear this burn.", panel.get_text(" ", strip=True))
        self.assertIn("Operator confirmed exposure.", panel.get_text(" ", strip=True))

    def test_questionable_health_shows_its_explanation(self):
        VirusTotalConfigurationFactory(enable=True)
        self.domain.health_status = HealthStatusFactory(health_status="Questionable")
        self.domain.burned_explanation = "Flagged during an assessment."
        self.domain.save(update_fields=["health_status", "burned_explanation"])
        self.domain.virustotal_recovery = True
        self.domain.save(update_fields=["virustotal_recovery"])

        response = self.client_auth.get(self.uri)

        self.assertContains(response, "Why this domain is questionable")
        self.assertContains(response, "Flagged during an assessment.")
        self.assertContains(response, "A clean VirusTotal recheck can restore this domain to Healthy.")
        self.assertNotContains(response, "Burn source")

    def test_expired_domain_shows_status_and_categorization_notices(self):
        VirusTotalConfigurationFactory(enable=True)
        self.domain.expiration = date.today() - timedelta(days=1)
        self.domain.auto_renew = True
        self.domain.expired = False
        self.domain.save(update_fields=["expiration", "auto_renew", "expired"])

        response = self.client_auth.get(self.uri)
        page = BeautifulSoup(response.content, "html.parser")

        expiry_notice = page.select_one("#details .infrastructure-status-note-danger[role='alert']")
        self.assertIsNotNone(expiry_notice)
        self.assertIn("Domain expired.", expiry_notice.get_text(" ", strip=True))
        health_notice = page.select_one("#health .infrastructure-status-note-warning[role='note']")
        self.assertIsNotNone(health_notice)
        self.assertIn("This domain has expired.", health_notice.get_text(" ", strip=True))
        self.assertIsNone(page.select_one("#health .js-domain-update"))
        self.assertNotContains(response, "Refresh categorization to poll VirusTotal")

    def test_active_domain_shows_disabled_virustotal_notice_until_enabled(self):
        configuration = VirusTotalConfigurationFactory(enable=False)
        response = self.client_auth.get(self.uri)
        page = BeautifulSoup(response.content, "html.parser")

        health_notice = page.select_one("#health .infrastructure-status-note-warning[role='note']")
        self.assertIsNotNone(health_notice)
        self.assertIn("The VirusTotal integration is disabled.", health_notice.get_text(" ", strip=True))
        self.assertIsNone(page.select_one("#health .js-domain-update"))
        self.assertIsNone(page.select_one("#details .infrastructure-status-note-danger"))

        configuration.enable = True
        configuration.save(update_fields=["enable"])
        response = self.client_auth.get(self.uri)
        page = BeautifulSoup(response.content, "html.parser")

        self.assertIsNone(page.select_one("#health .infrastructure-status-note"))
        self.assertIsNotNone(page.select_one("#health .js-domain-update"))

    def test_expired_registration_hides_refresh_even_with_future_expiration(self):
        VirusTotalConfigurationFactory(enable=True)
        self.domain.expired = True
        self.domain.save(update_fields=["expired"])
        self.assertFalse(self.domain.expired_by_date())

        response = self.client_auth.get(self.uri)
        health = BeautifulSoup(response.content, "html.parser").select_one("#health")

        self.assertIsNone(health.select_one(".js-domain-update"))
        self.assertIn("This domain has expired.", health.get_text(" ", strip=True))

    def test_health_tab_distinguishes_reserved_inventory_from_burned_health(self):
        VirusTotalConfigurationFactory(enable=True)
        self.domain.domain_status = DomainStatusFactory(domain_status="Reserved")
        self.domain.health_status = HealthStatusFactory(health_status="Burned")
        self.domain.save(update_fields=["domain_status", "health_status"])

        response = self.client_auth.get(self.uri)
        health = BeautifulSoup(response.content, "html.parser").select_one("#health")
        fields = {field.dt.get_text(strip=True): field.dd for field in health.select(".detail-field")}

        self.assertEqual(fields["Inventory status"].get_text(strip=True), "Reserved")
        self.assertIsNotNone(fields["Inventory status"].select_one(".library-tag-neutral"))
        self.assertEqual(fields["Health status"].get_text(strip=True), "Burned")
        self.assertIsNotNone(health.select_one(".js-domain-update"))

    def test_registrar_locked_domain_shows_locked_and_hides_checkout(self):
        self.domain.domain_status = DomainStatusFactory(domain_status="Available")
        self.domain.health_status = HealthStatusFactory(health_status="Healthy")
        self.domain.registrar_locked = True
        self.domain.save(update_fields=["domain_status", "health_status", "registrar_locked"])

        response = self.client_auth.get(self.uri)
        health = BeautifulSoup(response.content, "html.parser").select_one("#health")
        fields = {field.dt.get_text(strip=True): field.dd for field in health.select(".detail-field")}
        self.assertEqual(fields["Inventory status"].get_text(strip=True), "Locked")
        self.assertEqual(fields["Health status"].get_text(strip=True), "Healthy")
        self.assertNotContains(response, "Checkout Domain")

    def test_missing_report_shows_retry_date_in_health_tab(self):
        VirusTotalConfigurationFactory(enable=True)
        retry_date = date.today() + timedelta(days=7)
        Domain.objects.filter(pk=self.domain.pk).update(virustotal_retry_after=retry_date)
        response = self.client_auth.get(self.uri)
        health = BeautifulSoup(response.content, "html.parser").select_one("#health")
        self.assertIsNone(health.select_one(".js-domain-update"))
        self.assertIn("You can retry on " + date_format(retry_date, "DATE_FORMAT"), health.get_text(" ", strip=True))

    def test_domain_description_preserves_empty_table_headers_and_cells(self):
        self.domain.description = (
            "<p></p><table><thead><tr><th>First</th><th></th><th>Last</th></tr></thead>"
            "<tbody><tr><td>Left</td><td><p></p></td><td>Right</td></tr></tbody></table>"
        )
        self.domain.save(update_fields=["description"])

        response = self.client_auth.get(self.uri)
        soup = BeautifulSoup(response.content, "html.parser")
        description = soup.select_one("#domainDescription[data-rich-text-tables]")
        self.assertIsNone(description.select_one(":scope > p"))
        self.assertEqual([cell.get_text(strip=True) for cell in description.select("th")], ["First", "", "Last"])
        self.assertEqual([cell.get_text(strip=True) for cell in description.select("td")], ["Left", "", "Right"])

    def test_view_handles_list_category_values(self):
        self.domain.categorization = {"source": "demo", "categories": ["business", "technology"]}
        self.domain.save()

        response = self.client_auth.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Business, Technology")

    def test_domain_history_uses_compact_table_actions(self):
        checkout = HistoryFactory(domain=self.domain)
        ProjectAssignmentFactory(project=checkout.project, operator=self.user)

        response = self.client_auth.get(self.uri)

        self.assertContains(response, 'id="domain-history-table"')
        self.assertContains(response, 'class="table-row-actions"')
        self.assertContains(response, f'data-bs-target="#domain_history_detail_{checkout.id}"')
        self.assertContains(response, "Edit this history entry")
        self.assertContains(response, "Delete this history entry")


class DomainCreateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("shepherd:domain_create")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/domain_form.html")
        self.assertContains(response, 'id="id_description"')
        self.assertNotContains(response, "Operator context")

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(response.context["cancel_link"], reverse("shepherd:domains"))


class DomainUpdateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.domain = DomainFactory()
        cls.uri = reverse("shepherd:domain_update", kwargs={"pk": cls.domain.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/domain_form.html")

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("shepherd:domain_detail", kwargs={"pk": self.domain.pk}),
        )

    def test_editing_health_status_clears_virustotal_flag_and_preserves_explanation(self):
        self.domain.health_status = HealthStatusFactory(health_status="Burned")
        self.domain.virustotal_burned = True
        explanation = "Vendor has assigned the domain an undesirable category: Phishing."
        self.domain.burned_explanation = explanation
        self.domain.save(update_fields=["health_status", "virustotal_burned", "burned_explanation"])
        healthy = HealthStatusFactory(health_status="Healthy")

        response = self.client_auth.post(
            self.uri,
            {
                "name": self.domain.name,
                "creation": self.domain.creation.isoformat(),
                "expiration": self.domain.expiration.isoformat(),
                "domain_status": self.domain.domain_status_id,
                "whois_status": self.domain.whois_status_id,
                "health_status": healthy.pk,
            },
        )

        self.assertRedirects(response, reverse("shepherd:domain_detail", kwargs={"pk": self.domain.pk}))
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.health_status, healthy)
        self.assertFalse(self.domain.virustotal_burned)
        self.assertEqual(self.domain.burned_explanation, explanation)

    def test_domain_edit_preserves_lock_recorded_after_form_validation(self):
        save = DomainForm.save

        def sync_before_save(form):
            Domain.objects.filter(pk=self.domain.pk).update(registrar_locked=True)
            return save(form)

        with patch.object(DomainForm, "save", autospec=True, side_effect=sync_before_save):
            response = self.client_auth.post(
                self.uri,
                {
                    "name": self.domain.name,
                    "creation": self.domain.creation.isoformat(),
                    "expiration": self.domain.expiration.isoformat(),
                    "domain_status": self.domain.domain_status_id,
                    "whois_status": self.domain.whois_status_id,
                    "health_status": self.domain.health_status_id,
                    "description": "Reviewed inventory",
                    "registrar_locked_initial": "0",
                },
            )

        self.assertRedirects(response, self.domain.get_absolute_url())
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.registrar_locked)
        self.assertIn("Reviewed inventory", self.domain.description)

    def test_stale_lock_edit_preserves_checkout_inventory(self):
        available = DomainStatusFactory(domain_status="Available")
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        self.domain.domain_status = available
        self.domain.save(update_fields=["domain_status"])
        response = self.client_auth.get(self.uri)
        self.assertContains(response, f'name="domain_status_initial" value="{available.pk}"')
        Domain.objects.filter(pk=self.domain.pk).update(domain_status=unavailable)

        data = {
            "name": self.domain.name,
            "creation": self.domain.creation.isoformat(),
            "expiration": self.domain.expiration.isoformat(),
            "domain_status": available.pk,
            "domain_status_initial": available.pk,
            "whois_status": self.domain.whois_status_id,
            "health_status": self.domain.health_status_id,
            "registrar_locked_initial": "0",
            "registrar_locked": "on",
        }
        self.assertRedirects(self.client_auth.post(self.uri, data), self.domain.get_absolute_url())
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.registrar_locked)
        self.assertEqual(self.domain.domain_status, unavailable)

        reserved = DomainStatusFactory(domain_status="Reserved")
        data.update(domain_status=reserved.pk, domain_status_initial=unavailable.pk)
        self.assertRedirects(self.client_auth.post(self.uri, data), self.domain.get_absolute_url())
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, reserved)

    def test_current_checkout_locks_inventory_status_but_allows_other_edits(self):
        available = DomainStatusFactory(domain_status="Available")
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        self.domain.domain_status = unavailable
        self.domain.save(update_fields=["domain_status"])
        HistoryFactory(domain=self.domain, end_date=date.today() + timedelta(days=1))

        response = self.client_auth.get(self.uri)
        self.assertTrue(response.context["form"].fields["domain_status"].disabled)

        response = self.client_auth.post(
            self.uri,
            {
                "name": self.domain.name,
                "creation": self.domain.creation.isoformat(),
                "expiration": self.domain.expiration.isoformat(),
                "domain_status": available.pk,
                "domain_status_initial": unavailable.pk,
                "whois_status": self.domain.whois_status_id,
                "health_status": self.domain.health_status_id,
                "description": "Updated during checkout",
            },
        )
        self.assertRedirects(response, self.domain.get_absolute_url())
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, unavailable)
        self.assertIn("Updated during checkout", self.domain.description)

    def test_stale_inventory_edit_preserves_new_virustotal_burn(self):
        initial_revision = self.domain.virustotal_review_revision
        response = self.client_auth.get(self.uri)
        self.assertContains(response, f'name="review_revision_initial" value="{initial_revision}"')
        burned = HealthStatusFactory(health_status="Burned")
        Domain.objects.filter(pk=self.domain.pk).update(
            health_status=burned, virustotal_burned=True, last_health_check=date.today(),
            virustotal_review_revision=initial_revision + 1,
        )

        response = self.client_auth.post(self.uri, {
            "name": self.domain.name,
            "creation": self.domain.creation.isoformat(),
            "expiration": self.domain.expiration.isoformat(),
            "domain_status": DomainStatusFactory(domain_status="Reserved").pk,
            "whois_status": self.domain.whois_status_id,
            "health_status": self.domain.health_status_id,
            "review_revision_initial": initial_revision,
        })

        self.assertContains(response, "VirusTotal reviewed this domain while you were editing it.")
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.burned_by_virustotal)
        self.assertEqual(self.domain.last_health_check, date.today())

    def test_domain_edit_can_clear_registrar_lock(self):
        self.domain.registrar_locked = True
        self.domain.last_health_check = date.today()
        self.domain.save(update_fields=["registrar_locked", "last_health_check"])

        response = self.client_auth.get(self.uri)
        soup = BeautifulSoup(response.content, "html.parser")
        toggles = soup.select("#tab-pane-health .resource-toggle-grid-two .form-switch input")
        self.assertEqual([toggle["name"] for toggle in toggles], ["registrar_locked", "virustotal_recovery"])
        self.assertContains(response, 'name="registrar_locked_initial" value="1"')

        response = self.client_auth.post(
            self.uri,
            {
                "name": self.domain.name,
                "creation": self.domain.creation.isoformat(),
                "expiration": self.domain.expiration.isoformat(),
                "domain_status": self.domain.domain_status_id,
                "whois_status": self.domain.whois_status_id,
                "health_status": self.domain.health_status_id,
                "registrar_locked_initial": "1",
            },
        )

        self.assertRedirects(response, self.domain.get_absolute_url())
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.registrar_locked)
        self.assertEqual(self.domain.last_health_check, date.today())

    def test_recovery_checkbox_defaults_to_automatic_for_virustotal_burn_and_can_be_cleared(self):
        burned = HealthStatusFactory(health_status="Burned")
        self.domain.health_status = burned
        self.domain.save(update_fields=["health_status"])
        response = self.client_auth.get(self.uri)
        self.assertFalse(response.context["form"]["virustotal_recovery"].value())

        self.domain.virustotal_burned = True
        self.domain.virustotal_recovery = True
        self.domain.save(update_fields=["virustotal_burned", "virustotal_recovery"])
        response = self.client_auth.get(self.uri)
        self.assertTrue(response.context["form"]["virustotal_recovery"].value())
        self.assertContains(response, 'type="checkbox" name="virustotal_recovery"')

        response = self.client_auth.post(
            self.uri,
            {
                "name": self.domain.name,
                "creation": self.domain.creation.isoformat(),
                "expiration": self.domain.expiration.isoformat(),
                "domain_status": self.domain.domain_status_id,
                "whois_status": self.domain.whois_status_id,
                "health_status": burned.pk,
                "virustotal_recovery_present": "1",
            },
        )

        self.assertRedirects(response, reverse("shepherd:domain_detail", kwargs={"pk": self.domain.pk}))
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.burned_by_virustotal)
        self.assertFalse(self.domain.can_recover_with_virustotal)

    def test_editing_domain_sets_expiration_and_saves_questionable_explanation(self):
        questionable = HealthStatusFactory(health_status="Questionable")
        inventory_status = self.domain.domain_status
        explanation = "Flagged during an assessment."
        data = {
            "name": self.domain.name,
            "creation": (date.today() - timedelta(days=400)).isoformat(),
            "domain_status": inventory_status.pk,
            "whois_status": self.domain.whois_status_id,
            "health_status": questionable.pk,
            "burned_explanation": explanation,
            "virustotal_recovery": "on",
            "virustotal_recovery_present": "1",
        }
        for delta, expired in ((-1, True), (365, False)):
            data["expiration"] = (date.today() + timedelta(days=delta)).isoformat()
            response = self.client_auth.post(self.uri, data)

            self.assertRedirects(response, reverse("shepherd:domain_detail", kwargs={"pk": self.domain.pk}))
            self.domain.refresh_from_db()
            self.assertEqual(self.domain.expired, expired)
            self.assertEqual(self.domain.domain_status, inventory_status)
            self.assertEqual(self.domain.health_status, questionable)
            self.assertEqual(self.domain.burned_explanation, explanation)
            self.assertTrue(self.domain.virustotal_recovery)


class DomainDeleteViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.domain = DomainFactory()
        cls.Domain = DomainFactory._meta.model
        cls.uri = reverse("shepherd:domain_delete", kwargs={"pk": cls.domain.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "confirm_delete.html")

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("object_type", response.context)
        self.assertIn("object_to_be_deleted", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("shepherd:domain_detail", kwargs={"pk": self.domain.id}),
        )
        self.assertEqual(response.context["object_type"], "domain")
        self.assertEqual(response.context["object_to_be_deleted"], self.domain.name.upper())


class BurnViewTests(TestCase):
    """Collection of tests for :view:`shepherd.burn`."""

    def test_burn_heading_displays_unicode_with_canonical_hover_text(self):
        domain = DomainFactory(name="xn--bcher-kva.example")
        response = self.client_auth.get(reverse("shepherd:burn", kwargs={"pk": domain.pk}))
        self.assertContains(
            response,
            '<h1>Mark <span data-bs-toggle="tooltip" title="xn--bcher-kva.example">bücher.example</span> as burned</h1>',
            html=True,
        )

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.domain = DomainFactory()
        cls.uri = reverse("shepherd:burn", kwargs={"pk": cls.domain.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/burn.html")
        self.assertFalse(response.context["form"]["virustotal_recovery"].value())
        self.assertContains(response, 'type="checkbox" name="virustotal_recovery"')

    def test_manual_burn_replaces_virustotal_ownership(self):
        burned = HealthStatusFactory(health_status="Burned")
        inventory_status = self.domain.domain_status
        reason = "Vendor has assigned the domain an undesirable category: Phishing."
        self.domain.health_status = burned
        self.domain.burned_explanation = reason
        self.domain.virustotal_burned = True
        self.domain.save(update_fields=("health_status", "virustotal_burned", "burned_explanation"))

        response = self.client_auth.post(
            self.uri,
            {
                "burned_explanation": "Operator confirmed exposure.",
                "virustotal_recovery": "on",
            },
        )

        self.assertRedirects(response, reverse("shepherd:domain_detail", kwargs={"pk": self.domain.pk}) + "#health")
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, inventory_status)
        self.assertEqual(self.domain.health_status, burned)
        self.assertEqual(self.domain.burned_explanation, "Operator confirmed exposure.")
        self.assertFalse(self.domain.virustotal_burned)
        self.assertTrue(self.domain.virustotal_recovery)

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("domain_instance", response.context)
        self.assertIn("domain_name", response.context)
        self.assertIn("form", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("shepherd:domain_detail", kwargs={"pk": self.domain.id}),
        )
        self.assertEqual(response.context["domain_instance"], self.domain)
        self.assertEqual(response.context["domain_name"], self.domain.name)


class DomainImportTests(TestCase):
    def test_import_locks_existing_domain_before_applying_csv_fields(self):
        domain = DomainFactory(virustotal_review_revision=4, virustotal_tags=["reviewed"])
        row = Dataset((domain.pk, "Updated registrar"), headers=["id", "registrar"])

        with CaptureQueriesContext(connection) as queries:
            DomainResource().import_data(row, raise_errors=True)

        first_domain_read = next(
            query["sql"] for query in queries if 'FROM "shepherd_domain"' in query["sql"]
        )
        self.assertIn("FOR UPDATE", first_domain_read)
        domain.refresh_from_db()
        self.assertEqual(domain.registrar, "Updated registrar")
        self.assertEqual(domain.virustotal_review_revision, 4)
        self.assertEqual(domain.virustotal_tags, ["reviewed"])

    def test_inventory_status_only_applies_to_new_domains(self):
        unavailable = DomainStatusFactory(domain_status="Unavailable")
        DomainStatusFactory(domain_status="Reserved")
        domain = DomainFactory(domain_status=unavailable)
        creation, expiration = domain.creation.isoformat(), domain.expiration.isoformat()
        health, whois = domain.health_status.health_status, domain.whois_status.whois_status
        data = Dataset(
            (domain.pk, domain.name, "Available", "Updated registrar", creation, expiration, health, whois),
            ("", "new-import.example.com", "Reserved", "New registrar", creation, expiration, health, whois),
            headers=["id", "name", "domain_status", "registrar", "creation", "expiration", "health_status", "whois_status"],
        )

        DomainResource().import_data(data, raise_errors=True)

        domain.refresh_from_db()
        self.assertEqual(domain.domain_status, unavailable)
        self.assertEqual(domain.registrar, "Updated registrar")
        self.assertEqual(Domain.objects.get(name="new-import.example.com").domain_status.domain_status, "Reserved")


class DomainExportViewTests(TestCase):
    """Collection of tests for :view:`shepherd.export_domains_to_csv`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.num_of_domains = 10
        cls.domains = []
        cls.tags = ["tag1", "tag2", "tag3"]
        for domain_id in range(cls.num_of_domains):
            cls.domains.append(DomainFactory(tags=cls.tags))
        cls.uri = reverse("shepherd:export_domains_to_csv")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get("Content-Type"), "text/csv")

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)


# Tests related to :model:`shepherd.History`


class HistoryCreateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.HistoryCreate`."""

    def test_checkout_heading_displays_unicode_with_canonical_hover_text(self):
        domain = DomainFactory(name="xn--bcher-kva.example")
        response = self.client_mgr.get(reverse("shepherd:history_create", kwargs={"pk": domain.pk}))
        self.assertContains(
            response,
            '<h1>Check out <span data-bs-toggle="tooltip" title="xn--bcher-kva.example">bücher.example</span></h1>',
            html=True,
        )

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.domain = DomainFactory()
        cls.test_client = ClientFactory()
        cls.uri = reverse("shepherd:history_create", kwargs={"pk": cls.domain.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_invalid_legacy_registration_dates_return_form_error(self):
        project = ProjectFactory()
        ProjectAssignmentFactory(project=project, operator=self.mgr_user)
        available = DomainStatusFactory._meta.model.objects.get_or_create(domain_status="Available")[0]
        Domain.objects.filter(pk=self.domain.pk).update(
            creation=date.today() + timedelta(days=2),
            expiration=date.today() + timedelta(days=1),
            domain_status=available,
        )
        response = self.client_mgr.post(self.uri, {
            "client": project.client_id, "project": project.pk, "domain": self.domain.pk,
            "activity_type": ActivityTypeFactory().pk, "start_date": date.today(), "end_date": date.today(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].has_error("domain", "invalid_date"))
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, available)
        self.assertFalse(self.domain.history_set.exists())

    def test_past_expiration_blocks_checkout_without_a_stored_expired_flag(self):
        self.domain.expiration = date.today() - timedelta(days=1)
        self.domain.auto_renew = True
        self.domain.expired = False
        self.domain.save(update_fields=["expiration", "auto_renew", "expired"])

        response = self.client_mgr.get(self.uri)
        self.assertContains(response, "Domain expired.")
        self.assertNotContains(response, "expires within the next 30 days")
        self.assertNotContains(response, 'id="checkout-form"')

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["form"].fields["client"].queryset), 0)

        ClientInviteFactory(client=self.test_client, user=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["form"].fields["client"].queryset), 1)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/checkout.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("domain", response.context)
        self.assertIn("domain_name", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("shepherd:domain_detail", kwargs={"pk": self.domain.id}),
        )
        self.assertEqual(response.context["domain"], self.domain)
        self.assertEqual(response.context["domain_name"], self.domain.name)


class HistoryUpdateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.HistoryUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.entry = HistoryFactory()
        cls.uri = reverse("shepherd:history_update", kwargs={"pk": cls.entry.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(project=self.entry.project, operator=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/checkout.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("domain_name", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#history".format(reverse("shepherd:domain_detail", kwargs={"pk": self.entry.domain.pk})),
        )
        self.assertEqual(response.context["domain_name"], self.entry.domain.name)

    def test_edit_displays_domain_health_and_expiration_warnings(self):
        Domain.objects.filter(pk=self.entry.domain_id).update(
            health_status=HealthStatusFactory(health_status="Burned"),
            expiration=date.today() + timedelta(days=7),
            auto_renew=False,
        )
        response = self.client_mgr.get(self.uri)
        self.assertContains(response, "Domain is flagged as Burned!")
        self.assertContains(response, "Domain expires within the next 30 days and will not auto-renew.")

    def test_domain_and_operator_preserved_after_update(self):
        # Ensure the entry's project belongs to the same client for form validation
        self.entry.project.client = self.entry.client
        self.entry.project.save()

        # Store the original operator
        original_operator = self.entry.operator
        self.assertIsNotNone(original_operator, "Entry should have an operator before update")

        # Prepare form data for update - update the description field
        data = {
            "domain": DomainFactory(registrar_locked=True).pk,
            "client": self.entry.client.pk,
            "project": self.entry.project.pk,
            "start_date": self.entry.start_date.strftime("%Y-%m-%d"),
            "end_date": self.entry.end_date.strftime("%Y-%m-%d"),
            "activity_type": self.entry.activity_type.pk,
            "description": "Updated description to verify operator is preserved",
        }

        # Submit the update
        response = self.client_mgr.post(self.uri, data)
        self.assertEqual(response.status_code, 302)

        # Refresh the entry from the database
        original_domain_id = self.entry.domain_id
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.domain_id, original_domain_id)

        # Verify operator is still the original value
        self.assertIsNotNone(self.entry.operator, "Operator should not be null after update")
        self.assertEqual(
            self.entry.operator.pk,
            original_operator.pk,
            "Operator should be preserved after update",
        )
        self.assertEqual(self.entry.description, "Updated description to verify operator is preserved")


class HistoryDeleteViewTests(TestCase):
    """Collection of tests for :view:`shepherd.HistoryDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.domain = DomainFactory()
        cls.entry = HistoryFactory(domain=cls.domain)
        cls.uri = reverse("shepherd:history_delete", kwargs={"pk": cls.entry.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(project=self.entry.project, operator=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "confirm_delete.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("object_type", response.context)
        self.assertIn("object_to_be_deleted", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#history".format(reverse("shepherd:domain_detail", kwargs={"pk": self.domain.id})),
        )
        self.assertEqual(response.context["object_type"], "domain checkout")
        self.assertEqual(response.context["object_to_be_deleted"], self.entry)


class DomainReleaseViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainRelease`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)

        cls.available_status = DomainStatusFactory(domain_status="Available")
        cls.unavailable_status = DomainStatusFactory(domain_status="Unavailable")
        cls.domain = DomainFactory(reset_dns=False, domain_status=cls.unavailable_status)

        cls.start_date = date.today() - timedelta(days=10)
        cls.end_date = date.today() + timedelta(days=20)
        cls.checkout = HistoryFactory(
            domain=cls.domain,
            operator=cls.user,
            start_date=cls.start_date,
            end_date=cls.end_date,
        )
        ProjectAssignmentFactory(project=cls.checkout.project, operator=cls.user)
        cls.other_user_checkout = HistoryFactory(start_date=cls.start_date, end_date=cls.end_date)

        cls.uri = reverse("shepherd:ajax_domain_release", kwargs={"pk": cls.checkout.id})
        cls.failure_uri = reverse("shepherd:ajax_domain_release", kwargs={"pk": cls.other_user_checkout.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client_auth.post(self.uri)
        self.assertTrue(any(
            'FROM "shepherd_history"' in query["sql"] and "FOR UPDATE" in query["sql"] for query in queries
        ))

        self.domain.refresh_from_db()
        self.checkout.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        data = {"result": "success", "message": "Domain successfully released."}
        self.assertJSONEqual(force_str(response.content), data)
        self.assertEqual(self.domain.domain_status, self.available_status)
        self.assertEqual(self.checkout.end_date, date.today())

    def test_view_requires_login(self):
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_domain_release_failure(self):
        response = self.client_auth.post(self.failure_uri)
        self.assertEqual(response.status_code, 403)
        data = {
            "result": "error",
            "message": "You do not have permission to release this domain.",
        }
        self.assertJSONEqual(force_str(response.content), data)
        self.assertNotEqual(self.domain.domain_status, self.available_status)
        self.assertEqual(self.checkout.end_date, self.end_date)

    def test_invalid_registration_dates_preserve_reservation_on_release_and_delete(self):
        Domain.objects.filter(pk=self.domain.pk).update(expiration=self.domain.creation - timedelta(days=1))
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 422)
        self.assertIn("expiration date", response.json()["message"])
        response = self.client_auth.post(reverse("shepherd:history_delete", args=[self.checkout.pk]))
        self.assertRedirects(response, self.domain.get_absolute_url() + "#history", fetch_redirect_response=False)
        notices = list(get_messages(response.wsgi_request))
        self.assertEqual(len(notices), 1)
        self.assertIn("expiration date", str(notices[0]))
        self.checkout.refresh_from_db()
        self.domain.refresh_from_db()
        self.assertEqual(self.checkout.end_date, self.end_date)
        self.assertEqual(self.domain.domain_status, self.unavailable_status)

    def test_overdue_checkout_appears_in_my_assets_until_released(self):
        overdue_date = date.today() - timedelta(days=1)
        History.objects.filter(pk=self.checkout.pk).update(end_date=overdue_date)
        assets_url = reverse("shepherd:user_assets")

        assets = self.client_auth.get(assets_url)
        self.assertIn(self.checkout, assets.context["domains"])
        self.assertContains(assets, f'release-asset-url="{self.uri}"')

        self.assertEqual(self.client_auth.post(self.uri).status_code, 200)
        self.domain.refresh_from_db()
        self.checkout.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.available_status)
        self.assertEqual(self.checkout.end_date, overdue_date)
        self.assertNotIn(self.checkout, self.client_auth.get(assets_url).context["domains"])
        self.assertEqual(self.client_auth.post(self.uri).status_code, 409)

    def test_releasing_old_checkout_preserves_newer_checkout(self):
        self.assertEqual(self.client_auth.post(self.uri).status_code, 200)
        current = HistoryFactory(domain=self.domain, operator=self.user, end_date=self.end_date)
        Domain.objects.filter(pk=self.domain.pk).update(domain_status=self.unavailable_status)

        response = self.client_auth.post(self.uri)

        self.assertEqual(response.status_code, 409)
        self.domain.refresh_from_db()
        current.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.unavailable_status)
        self.assertEqual(current.end_date, self.end_date)

    def test_deleting_released_checkout_preserves_reservation(self):
        self.assertEqual(self.client_auth.post(self.uri).status_code, 200)
        reserved = DomainStatusFactory(domain_status="Reserved")
        Domain.objects.filter(pk=self.domain.pk).update(domain_status=reserved)
        self.checkout.delete()
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, reserved)

    def test_deleting_older_checkout_with_later_end_preserves_newer_booking(self):
        HistoryFactory(domain=self.domain, end_date=date.today())
        assets = self.client_auth.get(reverse("shepherd:user_assets"))
        self.assertNotIn(self.checkout, assets.context["domains"])
        self.checkout.delete()
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.unavailable_status)

    def test_future_checkout_must_be_deleted_to_cancel_it(self):
        self.checkout.start_date = date.today() + timedelta(days=2)
        self.checkout.save(update_fields=["start_date"])
        cancel_url = reverse("shepherd:history_delete", kwargs={"pk": self.checkout.pk})
        assets = self.client_auth.get(reverse("shepherd:user_assets"))
        self.assertContains(assets, f'href="{cancel_url}"')
        self.assertNotContains(assets, f'release-asset-url="{self.uri}"')

        release = self.client_auth.post(self.uri)
        self.assertEqual(release.status_code, 409)
        self.assertEqual(release.json()["message"], "Delete this checkout to cancel it before it starts.")
        self.checkout.refresh_from_db()
        self.domain.refresh_from_db()
        self.assertEqual(self.checkout.end_date, self.end_date)
        self.assertEqual(self.domain.domain_status, self.unavailable_status)

        self.assertEqual(self.client_auth.post(cancel_url).status_code, 302)
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.domain_status, self.available_status)
        self.assertFalse(self.domain.history_set.exists())


# Tests related to :model:`shepherd.StaticServer`


class ServerListViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerListView`."""

    @classmethod
    def setUpTestData(cls):
        StaticServer = StaticServerFactory._meta.model
        StaticServer.objects.all().delete()

        ServerStatus = ServerStatusFactory._meta.model
        ServerStatus.objects.all().delete()

        available_status = ServerStatusFactory(server_status="Available", id=1)
        other_status = ServerStatusFactory(server_status="Other", id=2)
        StaticServerFactory(ip_address="192.168.1.10", name="localhost", server_status=available_status)
        StaticServerFactory(ip_address="192.168.11.10", name="ghostwriter.local", server_status=available_status)
        StaticServerFactory(ip_address="192.200.20.30", name="mythic.local", server_status=other_status)
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("shepherd:servers")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/server_list.html")

    def test_empty_tag_cells_do_not_show_none(self):
        response = self.client_auth.get(self.uri)

        self.assertNotContains(response, '<span class="text-muted">None</span>')

    def test_server_library_uses_shared_library_layout(self):
        response = self.client_auth.get(self.uri)

        self.assertContains(response, 'class="library-page server-library-page d-grid gap-4"')
        self.assertContains(response, '<h2>Server Library</h2>')
        self.assertContains(response, 'class="filter-form library-filters server-library-filters"')
        self.assertContains(response, 'class="library-results server-library-results"')
        self.assertContains(response, "library-table library-table-wide")
        self.assertContains(response, "library-tag library-tag-success")
        self.assertContains(response, 'class="fas fa-cloud"')
        self.assertContains(response, 'data-1p-ignore="true"', count=2)
        self.assertNotContains(response, "btn btn-info col-2")
        self.assertNotContains(response, 'id="server-library-results-title"')

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("filter", response.context)
        self.assertIn("autocomplete", response.context)

    def test_autocomplete_serializes_user_controlled_values_as_json(self):
        payload = "'+(function(){window.serverNameXss=true})()+'</script>"
        server = StaticServerFactory._meta.model.objects.first()
        StaticServerFactory._meta.model.objects.filter(pk=server.pk).update(name=payload)

        response = self.client_auth.get(self.uri)
        content = force_str(response.content)
        match = re.search(
            r'<script id="server-autocomplete-data" type="application/json">(.*?)</script>',
            content,
            re.DOTALL,
        )

        self.assertIsNotNone(match)
        autocomplete = json.loads(match.group(1))
        self.assertIn(payload, autocomplete)
        self.assertNotIn("</script>", match.group(1))
        self.assertIn(r"\u003C/script\u003E", match.group(1))

    def test_tag_autocomplete_is_scoped_to_servers(self):
        server = StaticServerFactory._meta.model.objects.first()
        server.tags.add("server-only-tag")
        unrelated_project = ProjectFactory()
        unrelated_project.tags.add("project-only-tag")

        response = self.client_auth.get(self.uri)

        self.assertEqual(response.status_code, 200)
        self.assertIn("server-only-tag", response.context["tag_autocomplete_data"])
        self.assertNotIn("project-only-tag", response.context["tag_autocomplete_data"])

    def test_server_filtering(self):
        # Filter defaults to only showing available servers (id 1), so we should only see 2
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 2)

        # With a filter provided, the filter won't add an exclusion for status, so we should see three 3
        response = self.client_auth.get(f"{self.uri}?server=")
        self.assertEqual(response.status_code, 200)

        response = self.client_auth.get(f"{self.uri}?server=10")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 2)

        response = self.client_auth.get(f"{self.uri}?server=ghost")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 1)

        response = self.client_auth.get(f"{self.uri}?server=200")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 1)

        response = self.client_auth.get(f"{self.uri}?server_status=2")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["filter"].qs), 1)


class ServerDetailViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerDetailView`."""

    @classmethod
    def setUpTestData(cls):
        cls.server = StaticServerFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.extra_field_model = ExtraFieldModelFactory(
            model_internal_name="shepherd.StaticServer",
            model_display_name="Reusable Servers",
        )
        cls.extra_field = ExtraFieldSpecFactory(
            internal_name="network_role",
            display_name="Network Role",
            type="single_line_text",
            target_model=cls.extra_field_model,
        )
        cls.server.extra_fields = {"network_role": "Redirector"}
        cls.server.save(update_fields=["extra_fields"])

        cls.uri = reverse("shepherd:server_detail", kwargs={"pk": cls.server.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/server_detail.html")
        self.assertContains(response, 'class="infrastructure-detail-page"')
        self.assertContains(response, 'id="server-actions-button"')
        self.assertContains(response, 'id="server-details-heading"')
        self.assertContains(response, 'id="server-history-heading"')
        self.assertContains(response, 'id="server-notes-heading"')
        self.assertContains(response, 'id="server-extra-fields-heading"')
        self.assertContains(response, 'class="detail-layout"')
        self.assertContains(response, "data-table-frame")
        self.assertContains(response, "No project history yet")
        self.assertContains(response, "No notes yet")
        self.assertNotContains(response, "This server has no history.")
        self.assertNotContains(response, "There are no notes for this server.")
        self.assertNotContains(response, "project-details-table offset-2 col-8")
        self.assertNotContains(response, "serverDescriptionDropdown")
        self.assertNotContains(response, "table-striped")
        self.assertContains(response, "client-extra-fields-grid infrastructure-extra-fields-grid")
        self.assertContains(response, "Template reference")
        self.assertContains(response, "staticserver.extra_fields.network_role")
        self.assertContains(response, "Edit Extra Fields")
        self.assertContains(response, '<span class="tab-count-badge">1</span>')
        self.assertContains(
            response,
            reverse("shepherd:server_note_add", kwargs={"pk": self.server.pk}),
        )
        self.assertNotContains(response, 'class="dropdown-menu-btn"')

    def test_server_description_preserves_a_blank_table(self):
        self.server.description = '<p></p><table><tbody><tr><td colspan="2"></td></tr></tbody></table>'
        self.server.save(update_fields=["description"])

        response = self.client_auth.get(self.uri)
        soup = BeautifulSoup(response.content, "html.parser")
        description = soup.select_one('[aria-labelledby="server-description-heading"] [data-rich-text-tables]')
        self.assertIsNone(description.select_one(":scope > p"))
        cell = description.select_one("table tbody tr td")
        self.assertEqual(cell["colspan"], "2")
        self.assertEqual(cell.get_text(strip=True), "")

    def test_server_details_display_the_saved_description(self):
        self.server.description = "Server detail context"
        self.server.save(update_fields=["description"])

        response = self.client_auth.get(self.uri)

        self.assertContains(response, "Server detail context")

    def test_server_history_uses_compact_table_actions(self):
        checkout = ServerHistoryFactory(server=self.server)
        ProjectAssignmentFactory(project=checkout.project, operator=self.user)

        response = self.client_auth.get(self.uri)

        self.assertContains(response, 'id="server-history-table"')
        self.assertContains(response, 'class="table-row-actions"')
        self.assertContains(response, "Edit this history entry")
        self.assertContains(response, "Delete this history entry")


class ServerCreateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("shepherd:server_create")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/server_form.html")
        self.assertContains(response, 'id="id_description"')
        self.assertNotContains(response, "Operator context")
        soup = BeautifulSoup(response.content, "html.parser")
        prefix = response.context["addresses"].prefix
        self.assertEqual(
            soup.find(id=f"formset-{prefix}").get("data-formset-prefix"), prefix
        )
        prototype = soup.find(id=f"empty-form-{prefix}")
        delete_button = prototype.select_one(".formset-actions .formset-del-button")
        self.assertIsNotNone(delete_button)
        self.assertNotIn("col-8", delete_button.get("class", []))
        self.assertContains(response, "js/collection-add-footer.js")

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("addresses", response.context)
        self.assertEqual(response.context["cancel_link"], reverse("shepherd:servers"))


class ServerUpdateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.server = StaticServerFactory()
        cls.uri = reverse("shepherd:server_update", kwargs={"pk": cls.server.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/server_form.html")

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("addresses", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("shepherd:server_detail", kwargs={"pk": self.server.pk}),
        )


class ServerDeleteViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.server = StaticServerFactory()
        cls.uri = reverse("shepherd:server_delete", kwargs={"pk": cls.server.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "confirm_delete.html")

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("object_type", response.context)
        self.assertIn("object_to_be_deleted", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("shepherd:server_detail", kwargs={"pk": self.server.id}),
        )
        self.assertEqual(response.context["object_type"], "static server")
        self.assertEqual(response.context["object_to_be_deleted"], self.server.ip_address)


class ServerExportViewTests(TestCase):
    """Collection of tests for :view:`shepherd.export_servers_to_csv`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.num_of_servers = 10
        cls.servers = []
        cls.tags = ["tag1", "tag2", "tag3"]
        for server_id in range(cls.num_of_servers):
            cls.servers.append(StaticServerFactory(tags=cls.tags))
        cls.uri = reverse("shepherd:export_servers_to_csv")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get("Content-Type"), "text/csv")

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)


# Tests related to :model:`shepherd.ServerHistory`


class ServerHistoryCreateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.HistoryCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.server = StaticServerFactory()
        cls.test_client = ClientFactory()
        cls.uri = reverse("shepherd:server_history_create", kwargs={"pk": cls.server.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["form"].fields["client"].queryset), 0)

        ClientInviteFactory(client=self.test_client, user=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["form"].fields["client"].queryset), 1)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/server_checkout.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("server", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            reverse("shepherd:server_detail", kwargs={"pk": self.server.id}),
        )
        self.assertEqual(response.context["server"], self.server)


class ServerHistoryUpdateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerHistoryUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.entry = ServerHistoryFactory()
        cls.uri = reverse("shepherd:server_history_update", kwargs={"pk": cls.entry.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(project=self.entry.project, operator=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/server_checkout.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#infrastructure".format(reverse("rolodex:project_detail", kwargs={"pk": self.entry.project.id})),
        )

    def test_operator_preserved_after_update(self):
        """Test that the operator field is preserved (not set to null) after an update."""
        # Ensure the entry's project belongs to the same client for form validation
        self.entry.project.client = self.entry.client
        self.entry.project.save()

        # Store the original operator
        original_operator = self.entry.operator
        self.assertIsNotNone(original_operator, "Entry should have an operator before update")

        # Prepare form data for update - update the description field
        data = {
            "server": self.entry.server.pk,
            "client": self.entry.client.pk,
            "project": self.entry.project.pk,
            "start_date": self.entry.start_date.strftime("%Y-%m-%d"),
            "end_date": self.entry.end_date.strftime("%Y-%m-%d"),
            "activity_type": self.entry.activity_type.pk,
            "server_role": self.entry.server_role.pk,
            "description": "Updated server description to verify operator is preserved",
        }

        # Submit the update
        response = self.client_mgr.post(self.uri, data)
        self.assertEqual(response.status_code, 302)

        # Refresh the entry from the database
        self.entry.refresh_from_db()

        # Verify operator is still the original value
        self.assertIsNotNone(self.entry.operator, "Operator should not be null after update")
        self.assertEqual(
            self.entry.operator.pk,
            original_operator.pk,
            "Operator should be preserved after update",
        )
        self.assertEqual(self.entry.description, "Updated server description to verify operator is preserved")


class ServerHistoryDeleteViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerHistoryDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.entry = ServerHistoryFactory()
        cls.uri = reverse("shepherd:server_history_delete", kwargs={"pk": cls.entry.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(project=self.entry.project, operator=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "confirm_delete.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertIn("object_type", response.context)
        self.assertIn("object_to_be_deleted", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#infrastructure".format(reverse("rolodex:project_detail", kwargs={"pk": self.entry.project.id})),
        )
        self.assertEqual(response.context["object_type"], "server checkout")
        self.assertEqual(response.context["object_to_be_deleted"], self.entry)


class ServerReleaseViewTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerRelease`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)

        cls.available_status = ServerStatusFactory(server_status="Available")
        cls.unavailable_status = ServerStatusFactory(server_status="Unavailable")
        cls.server = StaticServerFactory(server_status=cls.unavailable_status)

        cls.start_date = date.today() - timedelta(days=10)
        cls.end_date = date.today() + timedelta(days=20)
        cls.other_user_checkout = ServerHistoryFactory(
            server=cls.server, start_date=cls.start_date, end_date=cls.end_date
        )
        cls.checkout = ServerHistoryFactory(
            server=cls.server,
            operator=cls.user,
            start_date=cls.start_date,
            end_date=cls.end_date,
        )
        ProjectAssignmentFactory(project=cls.checkout.project, operator=cls.user)

        cls.uri = reverse("shepherd:ajax_server_release", kwargs={"pk": cls.checkout.id})
        cls.failure_uri = reverse("shepherd:ajax_server_release", kwargs={"pk": cls.other_user_checkout.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def tearDown(self):
        self.server.server_status = self.unavailable_status
        self.server.save()
        self.checkout.end_date = self.end_date
        self.checkout.save()
        self.checkout.refresh_from_db()
        self.server.refresh_from_db()

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.post(self.uri)

        self.server.refresh_from_db()
        self.checkout.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        data = {"result": "success", "message": "Server successfully released."}
        self.assertJSONEqual(force_str(response.content), data)
        self.assertEqual(self.server.server_status, self.available_status)
        self.assertEqual(self.checkout.end_date, date.today())

    def test_view_requires_login(self):
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_late_release_preserves_historical_end_date(self):
        yesterday = date.today() - timedelta(days=1)
        self.checkout.end_date = yesterday
        self.checkout.save(update_fields=["end_date"])
        self.assertEqual(self.client_auth.post(self.uri).status_code, 200)
        self.checkout.refresh_from_db()
        self.server.refresh_from_db()
        self.assertEqual(self.checkout.end_date, yesterday)
        self.assertEqual(self.server.server_status, self.available_status)

    def test_future_server_checkout_offers_cancellation_and_refuses_release(self):
        self.checkout.start_date = date.today() + timedelta(days=1)
        self.checkout.save(update_fields=["start_date"])
        page = self.client_auth.get(reverse("shepherd:user_assets"))
        self.assertContains(page, reverse("shepherd:server_history_delete", args=[self.checkout.pk]))
        self.assertNotContains(page, self.uri)
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 409)
        self.server.refresh_from_db()
        self.checkout.refresh_from_db()
        self.assertEqual(self.server.server_status, self.unavailable_status)
        self.assertEqual(self.checkout.end_date, self.end_date)

    def test_superseded_checkout_cannot_release_server(self):
        ServerHistoryFactory(server=self.server, end_date=self.checkout.end_date)
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 409)
        self.server.refresh_from_db()
        self.checkout.refresh_from_db()
        self.assertEqual(self.server.server_status, self.unavailable_status)
        self.assertEqual(self.checkout.end_date, self.end_date)

    def test_server_release_failure(self):
        response = self.client_auth.post(self.failure_uri)
        self.assertEqual(response.status_code, 403)
        data = {
            "result": "error",
            "message": "You do not have permission to release this server.",
        }
        self.assertJSONEqual(force_str(response.content), data)
        self.assertNotEqual(self.server.server_status, self.available_status)
        self.assertEqual(self.checkout.end_date, self.end_date)


# Tests related to :model:`shepherd.TransientServer`


class TransientServerCreateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.TransientServerCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.project = ProjectFactory()
        cls.uri = reverse("shepherd:vps_create", kwargs={"pk": cls.project.id})
        cls.redirect_uri = "{}#infrastructure".format(reverse("rolodex:project_detail", kwargs={"pk": cls.project.id}))

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(operator=self.user, project=self.project)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/vps_form.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#infrastructure".format(reverse("rolodex:project_detail", kwargs={"pk": self.project.id})),
        )

    def form_data(
        self,
        ip_address=None,
        aux_address=None,
        name=None,
        activity_type_id=None,
        server_role_id=None,
        server_provider_id=None,
        description=None,
        **kwargs,
    ):
        return TransientServerForm(
            data={
                "ip_address": ip_address,
                "aux_address": aux_address,
                "aux_address_0": aux_address[0],
                "aux_address_1": aux_address[1],
                "aux_address_2": aux_address[2],
                "name": name,
                "activity_type": activity_type_id,
                "server_role": server_role_id,
                "server_provider": server_provider_id,
                "description": description,
            },
        )

    def test_duplicate_server_submission(self):
        dupe_ip = "1.2.3.4"
        dupe_aux_ip = ["1.2.3.5", "1.2.3.6", "1.2.3.7"]

        # Create a base cloud server
        vps_server = TransientServerFactory(project=self.project)

        # Create a static server with the same IP address and check it out to the project
        static_server = StaticServerFactory()
        _ = AuxServerAddressFactory(static_server=static_server, ip_address=dupe_ip)
        ServerHistoryFactory(server=static_server, project=self.project)

        vps_server_dict = vps_server.__dict__.copy()
        vps_server_dict["ip_address"] = dupe_ip
        vps_server_dict["aux_address"] = dupe_aux_ip
        data = self.form_data(**vps_server_dict)

        response = self.client_mgr.post(self.uri, data.data)
        messages = list(get_messages(response.wsgi_request))

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.redirect_uri)
        self.assertEqual(len(messages), 2)
        self.assertTrue(any(
            "Server successfully added to the project." in str(message) for message in
            messages))
        self.assertTrue(any("You have 2 server(s) that share one or more of the provided IP addresses." in str(message) for message in messages))

        # Try to add a cloud server with shared IP addresses
        vps_server_dict = vps_server.__dict__.copy()
        vps_server_dict["ip_address"] = dupe_ip
        data = self.form_data(**vps_server_dict)

        response = self.client_mgr.post(self.uri, data.data)
        messages = list(get_messages(response.wsgi_request))

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.redirect_uri)
        self.assertEqual(len(messages), 2)
        # The total is now 4 because the cloud server shares an IP with the static server, the original VPS, and the previous test VPS
        self.assertTrue(any(
            "You have 4 server(s) that share one or more of the provided IP addresses." in str(message) for message in
            messages))

class TransientServerUpdateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.TransientServerUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.server = TransientServerFactory()
        cls.uri = reverse("shepherd:vps_update", kwargs={"pk": cls.server.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(operator=self.user, project=self.server.project)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/vps_form.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#infrastructure".format(reverse("rolodex:project_detail", kwargs={"pk": self.server.project.id})),
        )


class TransientServerDeleteViewTests(TestCase):
    """Collection of tests for :view:`shepherd.TransientServerDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.server = TransientServerFactory()
        cls.TransientServer = TransientServerFactory._meta.model
        cls.uri = reverse("shepherd:ajax_delete_vps", kwargs={"pk": cls.server.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.TransientServer.objects.all().exists())
        data = {"result": "success", "message": "VPS successfully deleted!"}
        self.assertJSONEqual(force_str(response.content), data)

    def test_view_requires_login_and_permissions(self):
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 403)

        ProjectAssignmentFactory(operator=self.user, project=self.server.project)
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 200)


# Tests related to :model:`shepherd.DomainServerConnection`


class DomainServerConnectionCreateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainServerConnectionCreate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.project = ProjectFactory()
        cls.uri = reverse("shepherd:link_create", kwargs={"pk": cls.project.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(operator=self.user, project=self.project)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/connect_form.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#infrastructure".format(reverse("rolodex:project_detail", kwargs={"pk": self.project.id})),
        )


class DomainServerConnectionUpdateViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainServerConnectionUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.entry = DomainServerConnectionFactory()
        cls.uri = reverse("shepherd:link_update", kwargs={"pk": cls.entry.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 302)

        ProjectAssignmentFactory(operator=self.user, project=self.entry.project)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_uses_correct_template(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/connect_form.html")

    def test_custom_context_exists(self):
        response = self.client_mgr.get(self.uri)
        self.assertIn("cancel_link", response.context)
        self.assertEqual(
            response.context["cancel_link"],
            "{}#infrastructure".format(reverse("rolodex:project_detail", kwargs={"pk": self.entry.project.id})),
        )


class DomainServerConnectionDeleteViewTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainServerConnectionDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.entry = DomainServerConnectionFactory()
        cls.DomainServerConnection = DomainServerConnectionFactory._meta.model
        cls.uri = reverse("shepherd:ajax_delete_domain_link", kwargs={"pk": cls.entry.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.post(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.DomainServerConnection.objects.all().exists())
        data = {"result": "success", "message": "Link successfully deleted!"}
        self.assertJSONEqual(force_str(response.content), data)

    def test_view_requires_login_and_permissions(self):
        response = self.client.post(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 403)

        ProjectAssignmentFactory(operator=self.user, project=self.entry.project)
        response = self.client_auth.post(self.uri)
        self.assertEqual(response.status_code, 200)


# Tests related to multi-model views


class UserAssetsViewTests(TestCase):
    """Collection of tests for :view:`shepherd.user_assets`."""

    @classmethod
    def setUpTestData(cls):
        cls.History = HistoryFactory._meta.model
        cls.ServerHistory = ServerHistoryFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)

        domain_status = DomainStatusFactory(domain_status="Unavailable")
        server_status = ServerStatusFactory(server_status="Unavailable")

        cls.project = ProjectFactory()
        ProjectAssignmentFactory(project=cls.project, operator=cls.user)
        for _ in range(3):
            HistoryFactory(project=cls.project, operator=cls.user, domain=DomainFactory(domain_status=domain_status))
            ServerHistoryFactory(
                project=cls.project, operator=cls.user,
                server=StaticServerFactory(server_status=server_status),
            )

        cls.domains_qs = cls.History.objects.all().order_by("end_date")
        cls.servers_qs = cls.ServerHistory.objects.all().order_by("end_date")

        cls.uri = reverse("shepherd:user_assets")

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

    def test_view_uses_correct_template(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "shepherd/checkouts_for_user.html")
        self.assertContains(response, 'class="active-assets-page"')
        self.assertContains(response, 'class="table-row-actions"', count=6)
        self.assertContains(response, "table-primary-link", count=12)
        self.assertNotContains(response, 'class="dropdown-menu-btn-table"')

    def test_revoked_access_hides_latest_checkout_and_its_predecessor(self):
        project = ProjectFactory()
        assignment = ProjectAssignmentFactory(operator=self.user, project=project)
        domain = HistoryFactory(operator=self.user, domain=self.domains_qs.first().domain, project=project)
        server = ServerHistoryFactory(operator=self.user, server=self.servers_qs.first().server, project=project)
        page = self.client_auth.get(self.uri)
        self.assertIn(domain, page.context["domains"])
        self.assertIn(server, page.context["servers"])
        assignment.delete()
        page = self.client_auth.get(self.uri)
        self.assertFalse(page.context["domains"].filter(domain=domain.domain).exists())
        self.assertFalse(page.context["servers"].filter(server=server.server).exists())
        for name, checkout in (("ajax_domain_release", domain), ("ajax_server_release", server)):
            self.assertEqual(self.client_auth.post(reverse("shepherd:" + name, args=[checkout.pk])).status_code, 403)

    def test_custom_context_exists(self):
        response = self.client_auth.get(self.uri)
        self.assertIn("domains", response.context)
        self.assertIn("servers", response.context)

        self.assertEqual(len(response.context["domains"]), len(self.domains_qs))
        self.assertEqual(len(response.context["servers"]), len(self.servers_qs))


class UpdateDomainBadgesViewTests(TestCase):
    """Collection of tests for :view:`shepherd.AjaxUpdateDomainBadges`."""

    @classmethod
    def setUpTestData(cls):
        cls.domain = DomainFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("shepherd:ajax_update_domain_badges", kwargs={"pk": cls.domain.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)


class UpdateServerBadgesViewTests(TestCase):
    """Collection of tests for :view:`shepherd.AjaxUpdateServerBadges`."""

    @classmethod
    def setUpTestData(cls):
        cls.server = StaticServerFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.uri = reverse("shepherd:ajax_update_server_badges", kwargs={"pk": cls.server.id})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)


class LoadProjectsViewTests(TestCase):
    """Collection of tests for :view:`shepherd.AjaxLoadProjects`."""

    @classmethod
    def setUpTestData(cls):
        cls.org = ClientFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("shepherd:ajax_load_projects") + "?client=%s" % cls.org.id

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 403)

        ClientInviteFactory(client=self.org, user=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_deleted_client_returns_only_a_reselection_prompt(self):
        self.org.delete()
        response = self.client_mgr.get(self.uri)
        self.assertContains(response, '<option value="">Client no longer exists. Select another client.</option>', html=True)
        self.assertContains(response, "<option", count=1)

    def test_invited_projects_are_hidden_and_multiple_direct_assignments_show_one_option(self):
        project = ProjectFactory(client=self.org)
        ClientInviteFactory(client=self.org, user=self.user)
        ProjectInviteFactory(project=project, user=self.user)
        for browser in (self.client_auth, self.client_mgr):
            response = browser.get(self.uri)
            self.assertNotContains(response, f'<option value="{project.pk}">')
            self.assertContains(response, "No assigned projects available for checkout.")

        ProjectAssignmentFactory.create_batch(2, project=project, operator=self.user)
        response = self.client_auth.get(self.uri)
        self.assertContains(response, f'<option value="{project.pk}">', count=1)

    def test_bad_parameters(self):
        response = self.client_mgr.get(f"{self.uri}foo")
        self.assertEqual(response.status_code, 400)


class LoadProjectViewTests(TestCase):
    """Collection of tests for :view:`shepherd.AjaxLoadProject`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory()
        cls.user = UserFactory(password=PASSWORD)
        cls.mgr_user = UserFactory(password=PASSWORD, role="manager")
        cls.uri = reverse("shepherd:ajax_load_project") + "?project=%s" % cls.project.id

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_mgr = Client()
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.client_mgr.login(username=self.mgr_user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        ProjectAssignmentFactory(project=self.project, operator=self.mgr_user)
        response = self.client_mgr.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_requires_login_and_permissions(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)

        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 403)

        ProjectInviteFactory(project=self.project, user=self.user)
        self.assertEqual(self.client_auth.get(self.uri).status_code, 403)
        self.assertEqual(self.client_mgr.get(self.uri).status_code, 403)

        ProjectAssignmentFactory(project=self.project, operator=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_project_response_contains_only_checkout_dates(self):
        self.project.bloodhound_api_key_id = "example-id"
        self.project.bloodhound_api_key_token = "example-token"
        self.project.save(update_fields=["bloodhound_api_key_id", "bloodhound_api_key_token"])
        ProjectAssignmentFactory(project=self.project, operator=self.user)
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"start_date": self.project.start_date.isoformat(), "end_date": self.project.end_date.isoformat()},
        )

    def test_bad_parameters(self):
        response = self.client_mgr.get(f"{self.uri}foo")
        self.assertEqual(response.status_code, 400)


class CheckoutAssignmentViewTests(TestCase):
    def test_checkout_forms_label_fields_and_require_a_direct_assignment(self):
        project = ProjectFactory()
        invitee = UserFactory()
        manager = UserFactory(role="manager")
        ClientInviteFactory(client=project.client, user=invitee)
        ProjectInviteFactory(project=project, user=invitee)
        activity = ActivityTypeFactory()
        role = ServerRoleFactory()
        DomainStatusFactory(domain_status="Unavailable")
        ServerStatusFactory(server_status="Unavailable")
        domain = DomainFactory(domain_status=DomainStatusFactory(domain_status="Available"))
        server = StaticServerFactory(server_status=ServerStatusFactory(server_status="Available"))
        common = {
            "client": project.client_id,
            "project": project.pk,
            "activity_type": activity.pk,
            "start_date": date.today(),
            "end_date": date.today(),
        }
        for route, asset, fields, checkouts in (
            ("history_create", domain, {"domain": domain.pk}, domain.history_set),
            ("server_history_create", server, {"server": server.pk, "server_role": role.pk}, server.serverhistory_set),
        ):
            with self.subTest(route=route):
                url = reverse(f"shepherd:{route}", args=[asset.pk])
                self.client.force_login(invitee)
                response = self.client.get(url)
                soup = BeautifulSoup(response.content, "html.parser")
                for field in ("client", "project", "activity_type", "start_date", "end_date", "description"):
                    label = soup.select_one(f'label[for="id_{field}"]')
                    self.assertIsNotNone(label, field)
                    self.assertTrue(label.get_text(strip=True).strip("*"), field)

                for user in (invitee, manager):
                    self.client.force_login(user)
                    response = self.client.post(url, {**common, **fields})
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.context["form"].has_error("project", "invalid_choice"))
                    self.assertFalse(checkouts.exists())

        ProjectAssignmentFactory(project=project, operator=manager)
        self.client.force_login(manager)
        for route, fields, asset in (
            ("history_create", {"domain": domain.pk}, domain),
            ("server_history_create", {"server": server.pk, "server_role": role.pk}, server),
        ):
            with self.subTest(route=route):
                response = self.client.post(reverse(f"shepherd:{route}", args=[asset.pk]), {**common, **fields})
                self.assertRedirects(
                    response, f"{project.get_absolute_url()}#infrastructure", fetch_redirect_response=False
                )


class DomainNoteUpdateTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainNoteUpdate`."""

    def test_create_and_edit_note_display_unicode_domain(self):
        note = DomainNoteFactory(operator=self.user, domain__name="xn--bcher-kva.example")
        for route, pk in (("domain_note_add", note.domain_id), ("domain_note_edit", note.pk)):
            with self.subTest(route=route):
                response = self.client_auth.get(reverse(f"shepherd:{route}", kwargs={"pk": pk}))
                self.assertContains(response, "Add operator context for bücher.example.")

    @classmethod
    def setUpTestData(cls):
        cls.DomainNote = DomainNoteFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)
        cls.note = DomainNoteFactory(operator=cls.user)
        cls.uri = reverse("shepherd:domain_note_edit", kwargs={"pk": cls.note.pk})
        cls.other_user_note = DomainNoteFactory()
        cls.other_user_uri = reverse("shepherd:domain_note_edit", kwargs={"pk": cls.other_user_note.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_permissions(self):
        response = self.client_auth.get(self.other_user_uri)
        self.assertEqual(response.status_code, 302)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)


class DomainNoteDeleteTests(TestCase):
    """Collection of tests for :view:`shepherd.DomainNoteDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.DomainNote = DomainNoteFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        self.DomainNote.objects.all().delete()
        note = DomainNoteFactory(operator=self.user)
        uri = reverse("shepherd:ajax_delete_domain_note", kwargs={"pk": note.pk})

        self.assertEqual(len(self.DomainNote.objects.all()), 1)

        response = self.client_auth.post(uri)
        self.assertEqual(response.status_code, 200)

        data = {"result": "success", "message": "Note successfully deleted!"}
        self.assertJSONEqual(force_str(response.content), data)

        self.assertEqual(len(self.DomainNote.objects.all()), 0)

    def test_view_permissions(self):
        note = DomainNoteFactory()
        uri = reverse("shepherd:ajax_delete_domain_note", kwargs={"pk": note.pk})

        response = self.client_auth.post(uri)
        self.assertEqual(response.status_code, 302)

    def test_view_requires_login(self):
        note = DomainNoteFactory()
        uri = reverse("shepherd:ajax_delete_domain_note", kwargs={"pk": note.pk})

        response = self.client.post(uri)
        self.assertEqual(response.status_code, 302)


class ServerNoteUpdateTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerNoteUpdate`."""

    @classmethod
    def setUpTestData(cls):
        cls.ServerNote = ServerNoteFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)
        cls.note = ServerNoteFactory(operator=cls.user)
        cls.uri = reverse("shepherd:server_note_edit", kwargs={"pk": cls.note.pk})
        cls.other_user_note = ServerNoteFactory()
        cls.other_user_uri = reverse("shepherd:server_note_edit", kwargs={"pk": cls.other_user_note.pk})

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        response = self.client_auth.get(self.uri)
        self.assertEqual(response.status_code, 200)

    def test_view_permissions(self):
        response = self.client_auth.get(self.other_user_uri)
        self.assertEqual(response.status_code, 302)

    def test_view_requires_login(self):
        response = self.client.get(self.uri)
        self.assertEqual(response.status_code, 302)


class ServerNoteDeleteTests(TestCase):
    """Collection of tests for :view:`shepherd.ServerNoteDelete`."""

    @classmethod
    def setUpTestData(cls):
        cls.ServerNote = ServerNoteFactory._meta.model
        cls.user = UserFactory(password=PASSWORD)

    def setUp(self):
        self.client = Client()
        self.client_auth = Client()
        self.client_auth.login(username=self.user.username, password=PASSWORD)
        self.assertTrue(self.client_auth.login(username=self.user.username, password=PASSWORD))

    def test_view_uri_exists_at_desired_location(self):
        self.ServerNote.objects.all().delete()
        note = ServerNoteFactory(operator=self.user)
        uri = reverse("shepherd:ajax_delete_server_note", kwargs={"pk": note.pk})

        self.assertEqual(len(self.ServerNote.objects.all()), 1)

        response = self.client_auth.post(uri)
        self.assertEqual(response.status_code, 200)

        data = {"result": "success", "message": "Note successfully deleted!"}
        self.assertJSONEqual(force_str(response.content), data)

        self.assertEqual(len(self.ServerNote.objects.all()), 0)

    def test_view_permissions(self):
        note = ServerNoteFactory()
        uri = reverse("shepherd:ajax_delete_server_note", kwargs={"pk": note.pk})

        response = self.client_auth.post(uri)
        self.assertEqual(response.status_code, 302)

    def test_view_requires_login(self):
        note = ServerNoteFactory()
        uri = reverse("shepherd:ajax_delete_server_note", kwargs={"pk": note.pk})

        response = self.client.post(uri)
        self.assertEqual(response.status_code, 302)
