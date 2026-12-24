# Standard Libraries
import logging
from datetime import date, timedelta

# Django Imports
from django.contrib import admin
from django.test import TestCase

from tablib import Dataset

# Ghostwriter Libraries
from ghostwriter.factories import (
    AuxServerAddressFactory,
    ClientFactory,
    DomainFactory,
    DomainNoteFactory,
    DomainServerConnectionFactory,
    DomainStatusFactory,
    HistoryFactory,
    ProjectAssignmentFactory,
    ProjectFactory,
    ServerHistoryFactory,
    ServerNoteFactory,
    ServerStatusFactory,
    StaticServerFactory,
    TransientServerFactory,
    UserFactory,
)
from ghostwriter.shepherd.resources import StaticServerResource
from ghostwriter.shepherd.forms import (
    BurnForm,
    CheckoutForm,
    DomainForm,
    DomainLinkForm,
    DomainNoteForm,
)
from ghostwriter.shepherd.forms_server import (
    AuxServerAddressForm,
    ServerAddressFormSet,
    ServerCheckoutForm,
    ServerForm,
    ServerNoteForm,
    TransientServerForm,
)

logging.disable(logging.CRITICAL)

PASSWORD = "SuperNaturalReporting!"


def instantiate_formset(formset_class, data, instance=None, initial=None):
    prefix = formset_class().prefix
    formset_data = {}
    for i, form_data in enumerate(data):
        for name, value in form_data.items():
            if isinstance(value, list):
                for j, inner in enumerate(value):
                    formset_data["{}-{}-{}_{}".format(prefix, i, name, j)] = inner
            else:
                formset_data["{}-{}-{}".format(prefix, i, name)] = value
    formset_data["{}-TOTAL_FORMS".format(prefix)] = len(data)
    formset_data["{}-INITIAL_FORMS".format(prefix)] = 0

    if instance:
        return formset_class(formset_data, instance=instance, initial=initial)
    else:
        return formset_class(formset_data, initial=initial)


class CheckoutFormTests(TestCase):
    """Collection of tests for :form:`shepherd.CheckoutForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.available_status = DomainStatusFactory(domain_status="Available")
        cls.unavailable_status = DomainStatusFactory(domain_status="Unavailable")
        cls.domain = DomainFactory(
            name="checkout-available.example",
            expiration=date.today() + timedelta(days=360),
            expired=False,
            auto_renew=True,
            domain_status=cls.available_status,
        )
        cls.unavailable_domain = DomainFactory(
            name="checkout-unavailable.example",
            domain_status=cls.unavailable_status,
            expiration=date.today() + timedelta(days=360),
            expired=False,
            auto_renew=True,
        )
        cls.expired_domain = DomainFactory(
            name="checkout-expired.example",
            expiration=date.today() - timedelta(days=30),
            auto_renew=False,
            expired=False,
            domain_status=cls.available_status,
        )
        cls.auto_renew_expired_domain = DomainFactory(
            name="checkout-auto-renew-expired.example",
            expiration=date.today() - timedelta(days=30),
            auto_renew=True,
            expired=False,
            domain_status=cls.available_status,
        )
        cls.set_expired_domain = DomainFactory(
            name="checkout-set-expired.example",
            expiration=date.today() + timedelta(days=30),
            auto_renew=True,
            expired=True,
            domain_status=cls.available_status,
        )
        cls.project = ProjectFactory()
        cls.user = UserFactory(password=PASSWORD)
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.other_user = UserFactory(password=PASSWORD)

    def setUp(self):
        pass

    def form_data(
        self,
        domain_id=None,
        start_date=None,
        end_date=None,
        note=None,
        client_id=None,
        project_id=None,
        activity_type_id=None,
        user=None,
        **kwargs,
    ):
        return CheckoutForm(
            data={
                "domain": domain_id,
                "start_date": start_date,
                "end_date": end_date,
                "note": note,
                "client": client_id,
                "project": project_id,
                "activity_type": activity_type_id,
            },
            user=user,
        )

    def test_valid_data(self):
        checkout = HistoryFactory(client=self.project.client, project=self.project, domain=self.domain)
        form = self.form_data(**checkout.__dict__, user=self.other_user)
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors.as_data()["client"][0].code, "invalid_choice")

        form = self.form_data(**checkout.__dict__, user=self.user)
        self.assertTrue(form.is_valid())

    def test_project_choices_require_project_access(self):
        ProjectFactory(client=self.project.client)
        checkout = HistoryFactory(client=self.project.client, project=self.project, domain=self.domain)
        forms = (
            self.form_data(**checkout.__dict__, user=self.user),
            CheckoutForm(user=self.user, instance=checkout),
        )
        for form in forms:
            with self.subTest(bound=form.is_bound):
                self.assertQuerySetEqual(form.fields["project"].queryset, [self.project])

    def test_edit_preserves_project_despite_submitted_reassignment(self):
        checkout = HistoryFactory(project=self.project)
        other = ProjectFactory(client=self.project.client)
        ProjectAssignmentFactory(project=other, operator=self.user)
        data = self.form_data(**checkout.__dict__, user=self.user).data
        data.update(project=other.pk, client=ClientFactory().pk)
        form = CheckoutForm(user=self.user, instance=checkout, data=data)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        checkout.refresh_from_db()
        self.assertEqual(checkout.project_id, self.project.pk)
        self.assertEqual(checkout.client_id, self.project.client_id)

    def test_completed_project_is_allowed_only_when_editing_checkout(self):
        self.project.complete = True
        self.project.save(update_fields=["complete"])
        checkout = HistoryFactory(client=self.project.client, project=self.project, domain=self.domain)
        form = self.form_data(**checkout.__dict__, user=self.user)

        self.assertFalse(form.is_valid())
        self.assertTrue(form.has_error("project", "invalid_choice"))

        edit_form = CheckoutForm(user=self.user, instance=checkout, data=form.data)
        self.assertTrue(edit_form.is_valid(), edit_form.errors)

    def test_invalid_start_date_preserves_field_error(self):
        checkout = HistoryFactory(client=self.project.client, project=self.project, domain=self.domain)
        data = dict(checkout.__dict__, start_date="invalid", end_date=date.today())
        form = self.form_data(**data, user=self.user)
        self.assertEqual(set(form.errors), {"start_date"})
        self.assertTrue(form.has_error("start_date", "invalid"))

    def test_invalid_dates(self):
        end_date = date.today()
        start_date = date.today() + timedelta(days=20)
        checkout = HistoryFactory(
            client=self.project.client,
            project=self.project,
            domain=self.domain,
        )
        data = dict(checkout.__dict__, start_date=start_date, end_date=end_date)
        form = self.form_data(**data, user=self.user)
        errors = form["end_date"].errors.as_data()

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "invalid")

    def test_new_checkout_cannot_end_in_the_past(self):
        checkout = HistoryFactory(
            client=self.project.client,
            project=self.project,
            domain=self.domain,
            start_date=date.today() - timedelta(days=2),
            end_date=date.today() - timedelta(days=1),
        )
        form = self.form_data(**checkout.__dict__, user=self.user)
        self.assertEqual(form["end_date"].errors, ["A new domain checkout cannot end in the past."])

        checkout.end_date = date.today()
        form = self.form_data(**checkout.__dict__, user=self.user)
        self.assertTrue(form.is_valid())

    def test_unavailable_domain(self):
        checkout = HistoryFactory(
            client=self.project.client,
            project=self.project,
            domain=self.unavailable_domain,
        )
        form = self.form_data(**checkout.__dict__, user=self.user)
        errors = form["domain"].errors.as_data()

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "unavailable")

    def test_expired_domain(self):
        # A domain with an expiration date in the past that is NOT set to auto-renew should fail validation
        checkout = HistoryFactory(client=self.project.client, project=self.project, domain=self.expired_domain)
        form = self.form_data(**checkout.__dict__, user=self.user)
        errors = form["domain"].errors.as_data()

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "expired")

        # An overdue recorded date blocks checkout even with auto-renew enabled.
        checkout = HistoryFactory(
            client=self.project.client, project=self.project, domain=self.auto_renew_expired_domain
        )
        form = self.form_data(**checkout.__dict__, user=self.user)
        errors = form["domain"].errors.as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "expired")

        # A domain flagged as expired should fail validation even with a good expiration date
        checkout = HistoryFactory(client=self.project.client, project=self.project, domain=self.set_expired_domain)
        form = self.form_data(**checkout.__dict__, user=self.user)
        errors = form["domain"].errors.as_data()

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "expired")


class DomainFormTests(TestCase):
    """Collection of tests for :form:`shepherd.DomainForm`."""

    @classmethod
    def setUpTestData(cls):
        pass

    def setUp(self):
        pass

    def form_data(
        self,
        name=None,
        registrar=None,
        creation=None,
        expiration=None,
        last_health_check=None,
        vt_permalink=None,
        description=None,
        burned_explanation=None,
        auto_renew=None,
        reset_dns=None,
        whois_status_id=None,
        health_status_id=None,
        domain_status_id=None,
        **kwargs,
    ):
        return DomainForm(
            data={
                "name": name,
                "registrar": registrar,
                "creation": creation,
                "expiration": expiration,
                "last_health_check": last_health_check,
                "vt_permalink": vt_permalink,
                "description": description,
                "burned_explanation": burned_explanation,
                "auto_renew": auto_renew,
                "reset_dns": reset_dns,
                "whois_status": whois_status_id,
                "health_status": health_status_id,
                "domain_status": domain_status_id,
            },
        )

    def test_valid_data(self):
        start_date = date.today()
        end_date = date.today() + timedelta(days=360)
        domain = DomainFactory()
        domain_dict = domain.__dict__
        domain_dict["name"] = "something.new"
        domain_dict["creation"] = start_date
        domain_dict["expiration"] = end_date

        form = self.form_data(**domain_dict)
        self.assertTrue(form.is_valid())

    def test_accepts_internationalized_domain_name(self):
        domain = DomainFactory()
        domain_dict = domain.__dict__.copy()
        domain_dict["name"] = "bücher.example"

        form = self.form_data(**domain_dict)

        self.assertTrue(form.is_valid(), form.errors)

    def test_rejects_idna_equivalent_of_existing_domain(self):
        domain = DomainFactory(name="xn--bcher-kva.example")
        data = {**domain.__dict__, "name": "bücher.example."}

        form = self.form_data(**data)

        self.assertEqual(form.errors["name"].as_data()[0].code, "unique")

    def test_allows_idna_equivalent_when_editing_same_domain(self):
        domain = DomainFactory(name="bücher.example")
        domain.refresh_from_db()
        self.assertEqual(domain.name, "xn--bcher-kva.example")
        form = self.form_data(**{**domain.__dict__, "name": "bücher.example"})
        form.instance = domain

        self.assertTrue(form.is_valid(), form.errors)

    def test_rejects_invalid_idn_characters(self):
        domain = DomainFactory()
        domain_dict = domain.__dict__.copy()
        domain_dict["name"] = "☕.example"

        form = self.form_data(**domain_dict)

        self.assertEqual(form.errors["name"].as_data()[0].code, "invalid_domain_name")

    def test_rejects_script_delimiters_in_domain_name(self):
        domain = DomainFactory()
        domain_dict = domain.__dict__.copy()
        domain_dict["name"] = "'+alert(1)+'"

        form = self.form_data(**domain_dict)

        self.assertEqual(form.errors["name"].as_data()[0].code, "invalid_domain_name")

    def test_rejects_existing_domain_name(self):
        domain = DomainFactory(name="existing.example")
        domain_dict = domain.__dict__.copy()
        domain_dict["name"] = "EXISTING.EXAMPLE"

        form = self.form_data(**domain_dict)

        self.assertEqual(form.errors["name"].as_data()[0].code, "unique")

    def test_allows_unchanged_domain_name(self):
        domain = DomainFactory(name="existing.example")
        form = self.form_data(**domain.__dict__)
        form.instance = domain

        self.assertTrue(form.is_valid(), form.errors)

    def test_invalid_dates(self):
        end_date = date.today()
        start_date = date.today() + timedelta(days=360)
        domain = DomainFactory()
        domain_dict = domain.__dict__
        domain_dict["name"] = "something.new"
        domain_dict["creation"] = start_date
        domain_dict["expiration"] = end_date

        form = self.form_data(**domain.__dict__)
        errors = form.errors.as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors["__all__"][0].code, "invalid_date")


class DomainLinkFormTests(TestCase):
    """Collection of tests for :form:`shepherd.DomainLinkForm`."""

    def test_domain_selector_displays_unicode_and_submits_checkout_id(self):
        checkout = HistoryFactory(project=self.project, domain__name="xn--bcher-kva.example")
        field = DomainLinkForm(project=self.project)["domain"]
        self.assertInHTML(f'<option value="{checkout.pk}">bücher.example ({checkout.activity_type})</option>', str(field))

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory()
        cls.domain = HistoryFactory(project=cls.project)
        cls.server = ServerHistoryFactory(project=cls.project)
        cls.vps = TransientServerFactory(project=cls.project)
        cls.link = DomainServerConnectionFactory(
            project=cls.project,
            domain=cls.domain,
            static_server=cls.server,
            transient_server=None,
        )
        cls.link_dict = cls.link.__dict__

    def setUp(self):
        pass

    def form_data(
        self,
        domain_id=None,
        static_server_id=None,
        transient_server_id=None,
        activity_type_id=None,
        **kwargs,
    ):
        return DomainLinkForm(
            data={
                "domain": domain_id,
                "static_server": static_server_id,
                "transient_server": transient_server_id,
                "activity_type": activity_type_id,
            },
            project=self.project,
        )

    def test_valid_data(self):
        link = self.link_dict.copy()
        form = self.form_data(**link)
        self.assertTrue(form.is_valid())

    def test_selecting_two_servers(self):
        link = self.link_dict.copy()
        link["transient_server_id"] = self.vps
        form = self.form_data(**link)
        errors = form.errors.as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors["__all__"][0].code, "invalid_selection")

    def test_stale_server_choice_preserves_field_error(self):
        for field in ("static_server", "transient_server"):
            with self.subTest(field=field):
                form = self.form_data(domain_id=self.domain.pk, **{field + "_id": -1})
                self.assertTrue(form.has_error(field, "invalid_choice"))
                self.assertEqual(set(form.errors), {field})

    def test_selecting_zero_servers(self):
        link = self.link_dict.copy()
        link["static_server_id"] = None
        link["transient_server_id"] = None
        form = self.form_data(**link)
        errors = form.errors.as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors["__all__"][0].code, "invalid_selection")


class BurnFormTests(TestCase):
    """Collection of tests for :form:`shepherd.BurnForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.domain = DomainFactory()
        cls.domain_dict = cls.domain.__dict__

    def setUp(self):
        pass

    def form_data(
        self,
        burned_explanation=None,
        **kwargs,
    ):
        return BurnForm(
            data={
                "burned_explanation": burned_explanation,
            },
        )

    def test_valid_data(self):
        domain = self.domain_dict.copy()
        form = self.form_data(**domain)
        self.assertTrue(form.is_valid())


class DomainNoteFormTests(TestCase):
    """Collection of tests for :form:`shepherd.DomainNoteForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.note = DomainNoteFactory()
        cls.note_dict = cls.note.__dict__

    def setUp(self):
        pass

    def form_data(
        self,
        note=None,
        **kwargs,
    ):
        return DomainNoteForm(
            data={
                "note": note,
            },
        )

    def test_valid_data(self):
        note = self.note_dict.copy()

        form = self.form_data(**note)
        self.assertTrue(form.is_valid())

    def test_blank_note(self):
        note = self.note_dict.copy()
        note["note"] = ""

        form = self.form_data(**note)
        errors = form["note"].errors.as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "required")

    def test_refreshed_layout(self):
        form = self.form_data()

        self.assertTrue(form.helper.form_show_labels)
        self.assertEqual(form.helper.layout.fields[0].css_class, "resource-note-field")
        self.assertEqual(
            form.helper.layout.fields[1].css_class,
            "resource-form-actions resource-note-actions",
        )


class ServerNoteFormTests(TestCase):
    """Collection of tests for :form:`shepherd.ServerNoteForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.note = ServerNoteFactory()
        cls.note_dict = cls.note.__dict__

    def setUp(self):
        pass

    def form_data(
        self,
        note=None,
        **kwargs,
    ):
        return ServerNoteForm(
            data={
                "note": note,
            },
        )

    def test_valid_data(self):
        note = self.note_dict.copy()

        form = self.form_data(**note)
        self.assertTrue(form.is_valid())

    def test_blank_note(self):
        note = self.note_dict.copy()
        note["note"] = ""

        form = self.form_data(**note)
        errors = form["note"].errors.as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "required")


class AuxServerAddressFormTests(TestCase):
    """Collection of tests for :form:`shepherd.AuxServerAddressForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.address = AuxServerAddressFactory()
        cls.address_dict = cls.address.__dict__

    def setUp(self):
        pass

    def form_data(
        self,
        primary=None,
        ip_address=None,
        static_server=None,
        **kwargs,
    ):
        return AuxServerAddressForm(
            data={
                "primary": primary,
                "ip_address": ip_address,
                "static_server": static_server,
            },
        )

    def test_valid_data(self):
        address = self.address_dict.copy()

        form = self.form_data(**address)
        self.assertTrue(form.is_valid())


class ServerAddressFormSetTests(TestCase):
    """Collection of tests for :form:`shepherd.ServerAddressFormSet`."""

    @classmethod
    def setUpTestData(cls):
        cls.server = StaticServerFactory()
        cls.server_dict = cls.server.__dict__
        cls.aux_addy_1 = AuxServerAddressFactory(static_server=cls.server, primary=False)
        cls.aux_addy_2 = AuxServerAddressFactory(static_server=cls.server, primary=False)
        cls.to_be_deleted = AuxServerAddressFactory(static_server=cls.server, primary=False)

    def form_data(self, data, **kwargs):
        return instantiate_formset(ServerAddressFormSet, data=data, instance=self.server)

    def test_valid_data(self):
        data = [self.aux_addy_1.__dict__, self.aux_addy_2.__dict__]
        form = self.form_data(data)
        self.assertTrue(form.is_valid())

    def test_multiple_primary_addresses(self):
        addy_1 = self.aux_addy_1.__dict__.copy()
        addy_2 = self.aux_addy_2.__dict__.copy()
        addy_1["primary"] = True
        addy_2["primary"] = True

        data = [addy_1, addy_2]
        form = self.form_data(data)
        errors = form.errors[1]["primary"].as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "duplicate")

    def test_duplicate_address(self):
        addy_1 = self.aux_addy_1.__dict__.copy()
        addy_2 = self.aux_addy_2.__dict__.copy()
        addy_2["ip_address"] = addy_1["ip_address"]

        data = [addy_1, addy_2]
        form = self.form_data(data)
        errors = form.errors[1]["ip_address"].as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "duplicate")

    def test_incomplete_address_form(self):
        addy_1 = self.aux_addy_1.__dict__.copy()
        addy_2 = self.aux_addy_2.__dict__.copy()
        addy_1["ip_address"] = ""
        addy_1["primary"] = True

        data = [addy_1, addy_2]
        form = self.form_data(data)
        errors = form.errors[0]["ip_address"].as_data()
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "incomplete")

    def test_address_delete(self):
        addy_1 = self.aux_addy_1.__dict__.copy()
        addy_2 = self.aux_addy_2.__dict__.copy()
        addy_1["ip_address"] = ""
        addy_1["primary"] = True
        addy_1["DELETE"] = True

        data = [addy_1, addy_2]
        form = self.form_data(data)
        self.assertTrue(form.is_valid())


class ServerFormTests(TestCase):
    """Collection of tests for :form:`shepherd.ServerForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.server = StaticServerFactory()
        cls.server_dict = cls.server.__dict__

    def setUp(self):
        pass

    def form_data(
        self,
        ip_address=None,
        name=None,
        server_status_id=None,
        server_provider_id=None,
        description=None,
        **kwargs,
    ):
        return ServerForm(
            data={
                "ip_address": ip_address,
                "name": name,
                "server_status": server_status_id,
                "server_provider": server_provider_id,
                "description": description,
            },
        )

    def test_active_checkout_preserves_status_during_metadata_edit(self):
        self.server.server_status = ServerStatusFactory(server_status="Unavailable")
        self.server.save()
        ServerHistoryFactory(server=self.server)
        data = self.form_data(**self.server.__dict__).data
        data.update(name="renamed.example", server_status=ServerStatusFactory(server_status="Available").pk)
        form = ServerForm(data=data, instance=self.server)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.server.refresh_from_db()
        self.assertEqual(self.server.name, "renamed.example")
        self.assertEqual(self.server.server_status.server_status, "Unavailable")

    def test_inventory_import_and_admin_preserve_active_reservation(self):
        unavailable = ServerStatusFactory(server_status="Unavailable")
        available = ServerStatusFactory(server_status="Available")
        self.server.server_status = unavailable
        self.server.save()
        ServerHistoryFactory(server=self.server)
        server_admin = admin.site._registry[type(self.server)]
        self.assertIn("server_status", server_admin.get_readonly_fields(None, self.server))

        rows = Dataset(headers=["id", "ip_address", "name", "server_status"])
        rows.append([self.server.pk, self.server.ip_address, "imported.example", available.server_status])
        StaticServerResource().import_data(rows, raise_errors=True)
        self.server.refresh_from_db()
        self.assertEqual(self.server.name, "imported.example")
        self.assertEqual(self.server.server_status, unavailable)

    def test_valid_data(self):
        server = self.server_dict.copy()
        server["ip_address"] = "1.1.1.1"

        form = self.form_data(**server)
        self.assertTrue(form.is_valid())

    def test_rejects_script_delimiters_in_server_name(self):
        server = self.server_dict.copy()
        server["ip_address"] = "1.1.1.1"
        server["name"] = "'+alert(1)+'"

        form = self.form_data(**server)

        self.assertEqual(form.errors["name"].as_data()[0].code, "invalid_server_name")


class ServerCheckoutFormTests(TestCase):
    """Collection of tests for :form:`shepherd.ServerCheckoutForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.unavailable_status = ServerStatusFactory(server_status="Unavailable")
        cls.server = StaticServerFactory(server_status=ServerStatusFactory(server_status="Available"))
        cls.unavailable_server = StaticServerFactory(server_status=cls.unavailable_status)
        cls.project = ProjectFactory()
        cls.user = UserFactory(password=PASSWORD)
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.other_user = UserFactory(password=PASSWORD)

    def setUp(self):
        pass

    def form_data(
        self,
        server_id=None,
        start_date=None,
        end_date=None,
        note=None,
        client_id=None,
        project_id=None,
        activity_type_id=None,
        server_role_id=None,
        user=None,
        **kwargs,
    ):
        return ServerCheckoutForm(
            data={
                "start_date": start_date,
                "end_date": end_date,
                "note": note,
                "server": server_id,
                "server_role": server_role_id,
                "client": client_id,
                "project": project_id,
                "activity_type": activity_type_id,
            },
            user=user,
        )

    def test_edit_preserves_original_server(self):
        checkout = ServerHistoryFactory(client=self.project.client, project=self.project, server=self.server)
        data = self.form_data(**checkout.__dict__, user=self.user).data
        data["server"] = StaticServerFactory().pk
        form = ServerCheckoutForm(user=self.user, data=data, instance=checkout)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        checkout.refresh_from_db()
        self.assertEqual(checkout.server_id, self.server.pk)

    def test_valid_data(self):
        checkout = ServerHistoryFactory(client=self.project.client, project=self.project, server=self.server)
        form = self.form_data(**checkout.__dict__, user=self.other_user)
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors.as_data()["client"][0].code, "invalid_choice")

        form = self.form_data(**checkout.__dict__, user=self.user)
        self.assertTrue(form.is_valid())

    def test_project_choices_require_project_access(self):
        ProjectFactory(client=self.project.client)
        checkout = ServerHistoryFactory(client=self.project.client, project=self.project, server=self.server)
        forms = (
            self.form_data(**checkout.__dict__, user=self.user),
            ServerCheckoutForm(user=self.user, instance=checkout),
        )
        for form in forms:
            with self.subTest(bound=form.is_bound):
                self.assertQuerySetEqual(form.fields["project"].queryset, [self.project])

    def test_edit_preserves_project_despite_submitted_reassignment(self):
        checkout = ServerHistoryFactory(project=self.project)
        other = ProjectFactory(client=self.project.client)
        ProjectAssignmentFactory(project=other, operator=self.user)
        data = self.form_data(**checkout.__dict__, user=self.user).data
        data.update(project=other.pk, client=ClientFactory().pk)
        form = ServerCheckoutForm(user=self.user, instance=checkout, data=data)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        checkout.refresh_from_db()
        self.assertEqual(checkout.project_id, self.project.pk)
        self.assertEqual(checkout.client_id, self.project.client_id)

    def test_completed_project_is_allowed_only_when_editing_checkout(self):
        self.project.complete = True
        self.project.save(update_fields=["complete"])
        checkout = ServerHistoryFactory(client=self.project.client, project=self.project, server=self.server)
        form = self.form_data(**checkout.__dict__, user=self.user)

        self.assertFalse(form.is_valid())
        self.assertTrue(form.has_error("project", "invalid_choice"))

        edit_form = ServerCheckoutForm(user=self.user, instance=checkout, data=form.data)
        self.assertTrue(edit_form.is_valid(), edit_form.errors)

    def test_invalid_start_date_preserves_field_error(self):
        checkout = ServerHistoryFactory(client=self.project.client, project=self.project, server=self.server)
        data = dict(checkout.__dict__, start_date="invalid", end_date=date.today())
        form = self.form_data(**data, user=self.user)
        self.assertEqual(set(form.errors), {"start_date"})
        self.assertTrue(form.has_error("start_date", "invalid"))

    def test_invalid_dates(self):
        end_date = date.today()
        start_date = date.today() + timedelta(days=20)
        checkout = ServerHistoryFactory(
            client=self.project.client,
            project=self.project,
            server=self.server,
        )
        data = dict(checkout.__dict__, start_date=start_date, end_date=end_date)
        form = self.form_data(**data, user=self.user)
        errors = form["end_date"].errors.as_data()

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "invalid")

    def test_reserved_server_and_past_checkout_are_rejected(self):
        self.server.server_status = ServerStatusFactory(server_status="Reserved")
        self.server.save()
        yesterday = date.today() - timedelta(days=1)
        checkout = ServerHistoryFactory(client=self.project.client, project=self.project, server=self.server,
                                        start_date=yesterday, end_date=yesterday)
        form = self.form_data(**checkout.__dict__, user=self.user)
        self.assertTrue(form.has_error("server", "unavailable"))
        self.assertTrue(form.has_error("end_date", "invalid"))
        edit = ServerCheckoutForm(user=self.user, data=form.data, instance=checkout)
        self.assertTrue(edit.is_valid(), edit.errors)

    def test_unavailable_server(self):
        checkout = ServerHistoryFactory(
            client=self.project.client,
            project=self.project,
            server=self.unavailable_server,
        )
        form = self.form_data(**checkout.__dict__, user=self.user)
        errors = form["server"].errors.as_data()

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "unavailable")


class TransientServerFormTests(TestCase):
    """Collection of tests for :form:`shepherd.TransientServerForm`."""

    @classmethod
    def setUpTestData(cls):
        cls.project = ProjectFactory()
        cls.server = TransientServerFactory(project=cls.project)
        cls.server_dict = cls.server.__dict__
        cls.user = UserFactory(password=PASSWORD)
        ProjectAssignmentFactory(operator=cls.user, project=cls.project)
        cls.other_user = UserFactory(password=PASSWORD)

    def setUp(self):
        pass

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

    def test_valid_data(self):
        server = self.server_dict.copy()
        server["ip_address"] = "1.1.1.1"

        form = self.form_data(**server)
        self.assertTrue(form.is_valid())
