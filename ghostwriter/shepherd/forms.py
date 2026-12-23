"""This contains all the forms used by the Shepherd application."""

# Standard Libraries
from datetime import date

# Django Imports
from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

# 3rd Party Libraries
from crispy_forms.bootstrap import TabHolder
from crispy_forms.helper import FormHelper
from crispy_forms.layout import HTML, ButtonHolder, Column, Div, Layout, Row, Submit

# Ghostwriter Libraries
from ghostwriter.api.utils import get_client_list
from ghostwriter.commandcenter.forms import ExtraFieldsField
from ghostwriter.modules.custom_layout_object import CustomTab, SwitchToggle
from ghostwriter.modules.reportwriter.forms import JinjaRichTextField
from ghostwriter.rolodex.models import Project
from ghostwriter.shepherd.models import (
    Domain,
    DomainNote,
    DomainServerConnection,
    History,
    ServerHistory,
    TransientServer,
)
from ghostwriter.shepherd.validators import unicode_domain_name, validate_inventory_domain_name


class CheckoutForm(forms.ModelForm):
    """
    Save an individual :model:`shepherd.History` associated with an individual
    :model:`shepherd.Domain`.
    """

    class Meta:
        model = History
        exclude = ("operator",)
        widgets = {
            "domain": forms.HiddenInput(),
            "start_date": forms.DateInput(
                format="%Y-%m-%d",
            ),
            "end_date": forms.DateInput(
                format="%Y-%m-%d",
            ),
        }

    def __init__(self, user=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["domain"].disabled = True
        data_projects_url = reverse("shepherd:ajax_load_projects")
        data_project_url = reverse("shepherd:ajax_load_project")
        overwatch_url = reverse("shepherd:ajax_domain_overwatch")

        for field in self.fields:
            self.fields[field].widget.attrs["autocomplete"] = "off"

        clients = get_client_list(user)
        self.fields["client"].queryset = clients
        self.fields["client"].empty_label = "-- Select a Client --"
        self.fields["client"].label = ""

        self.fields["activity_type"].empty_label = "-- Select Activity --"
        self.fields["activity_type"].label = ""
        self.fields["project"].empty_label = "-- Select a Client First --"
        self.fields["project"].label = ""
        self.fields["project"].queryset = Project.objects.none()
        self.fields["start_date"].widget.input_type = "date"
        self.fields["end_date"].widget.input_type = "date"
        self.fields["description"].widget.attrs["placeholder"] = "This domain will be used for..."
        self.fields["description"].label = ""
        self.helper = FormHelper()
        self.helper.form_method = "post"
        self.helper.form_show_labels = False
        self.helper.form_show_errors = False
        self.helper.attrs = {
            "data-projects-url": data_projects_url,
            "data-project-url": data_project_url,
            "overwatch-url": overwatch_url,
        }
        self.helper.form_id = "checkout-form"
        self.helper.layout = Layout(
            HTML(
                """
                <h4 class="icon project-icon">Project & Activity Information</h4>
                <hr>
                """
            ),
            "client",
            "project",
            Row(
                Column("start_date", css_class="col-md-6 mb-0"),
                Column("end_date", css_class="col-md-6 mb-0"),
                css_class="row g-3",
            ),
            "activity_type",
            HTML(
                """
                <h4 class="icon comment-icon">Additional Information</h4>
                <hr>
                """
            ),
            "description",
            "domain",
            ButtonHolder(
                HTML("""<a href="{{ cancel_link }}" class="btn btn-outline-secondary">Cancel</a>"""),
                Submit(
                    "submit",
                    "Save Changes" if self.instance.pk else "Check Out Domain",
                    css_class="btn btn-primary",
                ),
                css_class="resource-form-actions resource-form-actions-compact",
            ),
        )

        # Limit project choices to the selected client and the user's editable projects.
        projects = Project.user_editable(user)
        if self.instance.pk:
            self.fields["client"].disabled = True
            self.fields["project"].disabled = True
            self.fields["project"].queryset = projects.filter(pk=self.instance.project_id).distinct()
        elif "client" in self.data:
            try:
                client_id = int(self.data.get("client"))
                self.fields["project"].queryset = (
                    projects.filter(client_id=client_id, complete=False).order_by("codename").distinct()
                )
            except (ValueError, TypeError):  # pragma: no cover
                pass

    def clean_end_date(self):
        end_date = self.cleaned_data["end_date"]
        start_date = self.cleaned_data.get("start_date")

        # Check if end_date comes before the start_date
        if start_date is not None and end_date < start_date:
            raise ValidationError(_("The provided end date comes before the start date."), code="invalid")
        if self.instance.pk is None and end_date < date.today():
            raise ValidationError(_("A new domain checkout cannot end in the past."), code="invalid")
        return end_date

    def clean_domain(self):
        insert = bool(self.instance.pk is None)
        domain = self.cleaned_data["domain"]

        if insert:
            domain.validate_registration_dates()
            if domain.is_expired():
                raise ValidationError(_("This domain has expired!"), code="expired")
            if domain.registrar_locked:
                raise ValidationError(_("This domain is marked as locked by its registrar."), code="registrar_locked")
            if not domain.can_checkout:
                raise ValidationError(_("This domain is unavailable for checkout."), code="unavailable")
        return domain


class VirusTotalRecoveryForm(forms.ModelForm):
    virustotal_recovery = forms.BooleanField(
        label="Allow VirusTotal recovery",
        required=False,
        help_text=(
            "Turn this off to prevent automatic recovery to Healthy. "
            "VirusTotal still checks the domain and can mark it Burned if it finds a problem."
        ),
    )


class DomainForm(VirusTotalRecoveryForm):
    """
    Save an individual :model:`shepherd.Domain`.
    """

    extra_fields = ExtraFieldsField(Domain._meta.label)
    registrar_locked = forms.BooleanField(
        label="Registrar locked",
        required=False,
        help_text="Clear this after the registrar unlocks the domain. A later registrar sync can set it again.",
    )
    registrar_locked_initial = forms.CharField(required=False, widget=forms.HiddenInput)
    domain_status_initial = forms.IntegerField(required=False, widget=forms.HiddenInput)
    review_revision_initial = forms.IntegerField(required=False, widget=forms.HiddenInput)
    virustotal_recovery_present = forms.CharField(initial="1", required=False, widget=forms.HiddenInput)

    class Meta:
        model = Domain
        exclude = (
            "last_used_by",
            "categorization",
            "dns",
            "expired",
            "last_health_check",
        )
        widgets = {
            "creation": forms.DateInput(
                format="%Y-%m-%d",
            ),
            "expiration": forms.DateInput(
                format="%Y-%m-%d",
            ),
        }
        field_classes = {
            "description": JinjaRichTextField,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["domain_status_initial"] = self.instance.domain_status_id
            if self.instance.current_checkout():
                self.fields["domain_status"].disabled = True
                self.fields["domain_status"].help_text = "Wait for this domain's checkout to end or release it before trying to change inventory status."
            self.initial["review_revision_initial"] = self.instance.virustotal_review_revision
            self.initial["registrar_locked"] = self.instance.registrar_locked
            self.initial["registrar_locked_initial"] = "1" if self.instance.registrar_locked else "0"
        else:
            del self.fields["registrar_locked"]
            del self.fields["registrar_locked_initial"]
        for field in self.fields:
            self.fields[field].widget.attrs["autocomplete"] = "off"
        self.fields["name"].widget.attrs["placeholder"] = "ghostwriter.wiki"
        self.fields["registrar"].widget.attrs["placeholder"] = "Namecheap"
        self.fields["domain_status"].empty_label = "-- Select Status --"
        self.fields["whois_status"].empty_label = "-- Select Status --"
        self.fields["health_status"].empty_label = "-- Select Status --"
        self.fields["creation"].widget.input_type = "date"
        self.fields["expiration"].widget.input_type = "date"
        self.fields["description"].widget.attrs["placeholder"] = "This domain was purchased for..."
        self.fields["description"].label = ""
        self.fields["tags"].widget.attrs["placeholder"] = "phishing, categorized, ..."
        self.fields["name"].label = "Domain Name"
        self.fields["whois_status"].label = "WHOIS Status"
        self.fields["health_status"].label = "Health Status"
        self.fields["domain_status"].label = "Inventory Status"
        self.fields["burned_explanation"].help_text = "Explain a Questionable or Burned health status."
        self.fields["extra_fields"].label = ""

        has_extra_fields = bool(self.fields["extra_fields"].specs)

        self.helper = FormHelper()
        self.helper.form_method = "post"
        self.helper.form_show_errors = False
        self.helper.form_id = "checkout-form"
        self.helper.layout = Layout(
            TabHolder(
                CustomTab(
                    "Domain Information",
                    HTML(
                        """
                        <div class="form-section-heading mb-3">
                            <h2>Domain identity</h2>
                            <p>Record ownership, lifecycle, and library metadata for this reusable asset.</p>
                        </div>
                        """
                    ),
                    Row(
                        Column("name", css_class="col-md-6 mb-0"),
                        Column("registrar", css_class="col-md-6 mb-0"),
                        css_class="row g-3",
                    ),
                    Row(
                        Column("domain_status", css_class="col-md-6 mb-0"),
                        Column("tags", css_class="col-md-6 mb-0"),
                        css_class="row g-3",
                    ),
                    *(["domain_status_initial"] if self.instance.pk else []),
                    Row(
                        Column("creation", css_class="col-md-6 mb-0"),
                        Column("expiration", css_class="col-md-6 mb-0"),
                        css_class="row g-3",
                    ),
                    Div(
                        Div(SwitchToggle("auto_renew"), css_class="resource-toggle-item"),
                        Div(SwitchToggle("reset_dns"), css_class="resource-toggle-item"),
                        css_class="resource-toggle-grid resource-toggle-grid-two mb-3",
                    ),
                    "description",
                    link_css_class="icon domain-icon",
                    css_id="domain",
                ),
                CustomTab(
                    "Health",
                    HTML(
                        """
                        <div class="form-section-heading mb-3">
                            <h2>Health and categorization</h2>
                            <p>Track external reputation signals that determine whether this domain is safe to use.</p>
                        </div>
                        """
                    ),
                    Row(
                        Column("whois_status", css_class="col-md-6 mb-0"),
                        Column("health_status", css_class="col-md-6 mb-0"),
                        css_class="row g-3",
                    ),
                    "burned_explanation",
                    Div(
                        *(
                            [Div(SwitchToggle("registrar_locked"), css_class="resource-toggle-item")]
                            if self.instance.pk
                            else []
                        ),
                        Div(SwitchToggle("virustotal_recovery"), css_class="resource-toggle-item"),
                        css_class="resource-toggle-grid resource-toggle-grid-two mb-3",
                    ),
                    *(["registrar_locked_initial", "review_revision_initial"] if self.instance.pk else []),
                    "virustotal_recovery_present",
                    link_css_class="icon heartbeat-icon",
                    css_id="health",
                ),
                *(
                    [
                        CustomTab(
                            "Extra Fields",
                            "extra_fields",
                            link_css_class="icon custom-field-icon",
                            css_id="extra-fields",
                        )
                    ]
                    if has_extra_fields
                    else []
                ),
                template="tab.html",
                css_class="nav-justified",
                css_id="tab-bar",
            ),
            Div(
                HTML(
                    """
                    <span class="resource-form-actions-context">
                        {% if object.pk %}Editing {{ object.name }}{% else %}Adding a domain{% endif %}
                    </span>
                    """
                ),
                Div(
                    HTML("""<a href="{{ cancel_link }}" class="btn btn-outline-secondary">Cancel</a>"""),
                    Submit(
                        "submit",
                        "Save Changes" if self.instance.pk else "Add Domain",
                        css_class="btn btn-primary",
                    ),
                    css_class="resource-form-actions-buttons",
                ),
                css_class="resource-form-actions",
            ),
        )

    def clean_name(self):
        name = validate_inventory_domain_name.canonicalize(self.cleaned_data["name"])
        if Domain.objects.filter(name=name).exclude(pk=self.instance.pk).exists():
            raise ValidationError(
                _("Domain names must be unique and this one already exists in the library."),
                code="unique",
            )
        return name

    def clean_burned_explanation(self):
        if self.add_prefix("burned_explanation") not in self.data:
            return self.instance.burned_explanation
        return self.cleaned_data["burned_explanation"]

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get("virustotal_recovery_present") and self.add_prefix("virustotal_recovery") not in self.data:
            cleaned_data["virustotal_recovery"] = (
                "health_status" not in self.changed_data and self.instance.virustotal_recovery
            )
        return cleaned_data

    @transaction.atomic
    def save(self, commit=True):
        allow_recovery = self.instance.virustotal_recovery
        health_changed = "health_status" in self.changed_data

        if commit and not self.instance._state.adding:
            requested_status = self.instance.domain_status_id
            status_changed = (
                self.add_prefix("domain_status_initial") not in self.data
                or requested_status != self.cleaned_data["domain_status_initial"]
            )
            self.instance.refresh_from_db(
                fields=[
                    "domain_status",
                    "registrar_locked",
                    "virustotal_review_revision",
                    "last_health_check",
                    "last_used_by",
                    "expired",
                ],
                from_queryset=Domain.objects.select_for_update(),
            )
            if (
                status_changed
                and requested_status != self.instance.domain_status_id
                and not self.instance.current_checkout()
            ):
                self.instance.domain_status_id = requested_status
            previous_lock = self.cleaned_data.get("registrar_locked_initial")
            if previous_lock in {"0", "1"}:
                locked = self.cleaned_data["registrar_locked"]
                if locked != (previous_lock == "1"):
                    self.instance.registrar_locked = locked
        if self.instance._state.adding or {"expiration", "auto_renew"}.intersection(self.changed_data):
            self.instance.expired = self.instance.should_mark_expired(
                expiration_changed="expiration" in self.changed_data
            )
        domain = super().save(commit=commit)

        # Restore an enabled recovery choice after the database trigger resets it on health changes
        if commit and health_changed and allow_recovery:
            Domain.objects.filter(pk=domain.pk).update(virustotal_recovery=True)
        return domain


class DomainLinkForm(forms.ModelForm):
    """
    Save an individual :model:`shepherd.DomainServerConnection` linking an individual
    :model:`shepherd.Domain` with an individual :model:`shepherd.StaticServer` or
    :model:`shepherd.TransientServer`.
    """

    class Meta:
        model = DomainServerConnection
        exclude = ("project",)

    def __init__(self, project=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if project:
            self.fields["static_server"].queryset = ServerHistory.objects.filter(project=project).order_by(
                "activity_type", "server_role"
            )
            self.fields["transient_server"].queryset = TransientServer.objects.filter(project=project).order_by(
                "activity_type", "server_role"
            )
            self.fields["domain"].queryset = History.objects.filter(project=project).order_by("activity_type")
        for field in self.fields:
            self.fields[field].widget.attrs["autocomplete"] = "off"
        self.fields["domain"].empty_label = "-- Select a Domain [Required] --"
        self.fields["domain"].label_from_instance = lambda obj: f"{unicode_domain_name(obj.domain.name)} ({obj.activity_type})"

        self.fields["static_server"].empty_label = "-- Select Static Server --"
        self.fields[
            "static_server"
        ].label_from_instance = lambda obj: f"{obj.server.ip_address} ({obj.server_role} | {obj.activity_type})"

        self.fields["transient_server"].empty_label = "-- Select VPS --"
        self.fields[
            "transient_server"
        ].label_from_instance = lambda obj: f"{obj.ip_address} ({obj.server_role} | {obj.activity_type})"

        self.helper = FormHelper()
        self.helper.form_method = "post"
        self.helper.form_show_errors = False
        self.helper.form_show_labels = False
        self.helper.layout = Layout(
            HTML(
                """
                <p>First, select a domain checked-out for this project:</p>
                """
            ),
            "domain",
            HTML(
                """
                <p>Then set your subdomain (or "*" for a wildcard) and CDN endpoint (if any) used with this link:</p>
                """
            ),
            "subdomain",
            "endpoint",
            HTML(
                """
                <p>Finally, select either a static server checked-out for this project
                <em>or</em> a transient server to associate with the selected domain:</p>
                """
            ),
            Row(
                Column("static_server", css_class="col-md-6 mb-0"),
                Column("transient_server", css_class="col-md-6 mb-0"),
                css_class="row g-3",
            ),
            "project",
            ButtonHolder(
                HTML("""<a href="{{ cancel_link }}" class="btn btn-outline-secondary">Cancel</a>"""),
                Submit(
                    "submit",
                    "Save Connection" if self.instance.pk else "Create Connection",
                    css_class="btn btn-primary",
                ),
                css_class="resource-form-actions resource-form-actions-compact",
            ),
        )

    def clean(self):
        if "static_server" not in self.cleaned_data or "transient_server" not in self.cleaned_data:
            return
        if self.cleaned_data["static_server"] and self.cleaned_data["transient_server"]:
            raise ValidationError(_("Select only one server."), code="invalid_selection")
        if not self.cleaned_data["static_server"] and not self.cleaned_data["transient_server"]:
            raise ValidationError(_("You must select one server."), code="invalid_selection")


class DomainNoteForm(forms.ModelForm):
    """
    Save an individual :model:`shepherd.DomainNote` associated with an individual
    :model:`shepherd.Domain`.
    """

    class Meta:
        model = DomainNote
        fields = ("note",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = "post"
        self.helper.form_show_labels = True
        self.helper.layout = Layout(
            Div("note", css_class="resource-note-field"),
            Div(
                HTML(
                    """<span class="resource-form-actions-context">{% if object.pk %}Editing note{% else %}Adding note{% endif %}</span>"""
                ),
                Div(
                    HTML("""<a href="{{ cancel_link }}" class="btn btn-outline-secondary">Cancel</a>"""),
                    Submit("submit", "Save Note", css_class="btn btn-primary"),
                    css_class="resource-form-actions-buttons",
                ),
                css_class="resource-form-actions resource-note-actions",
            ),
        )

    def clean_note(self):
        note = self.cleaned_data["note"]
        # Check if note is empty
        if not note:
            raise ValidationError(
                _("You must provide some content for the note."),
                code="required",
            )
        return note


class BurnForm(VirusTotalRecoveryForm):
    """
    Update the ``burned_explanation`` field for an individual :model:`shepherd.Domain`.
    """

    class Meta:
        model = Domain
        fields = ("burned_explanation", "virustotal_recovery")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["burned_explanation"].widget.attrs["placeholder"] = "This domain was flagged for..."
        self.helper = FormHelper()
        self.helper.form_method = "post"
        self.helper.form_show_errors = False
        self.helper.layout = Layout(
            "burned_explanation",
            "virustotal_recovery",
            ButtonHolder(
                HTML(
                    """
                    <a href="{{ cancel_link }}" class="btn btn-outline-secondary">Cancel</a>
                    """
                ),
                Submit("submit", "Mark as Burned", css_class="btn btn-primary"),
                css_class="resource-form-actions resource-form-actions-compact",
            ),
        )
