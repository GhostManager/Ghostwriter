"""This contains all the model filters used by the Shepherd application."""

# Standard Libraries
from unicodedata import normalize

# Django Imports
from django import forms
from django.db.models import Q
from django.forms.widgets import TextInput
from django.utils.html import format_html

# 3rd Party Libraries
import django_filters
from crispy_forms.bootstrap import (
    Accordion,
    AccordionGroup,
    InlineCheckboxes,
    PrependedText,
)
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Div, HTML, ButtonHolder, Column, Layout, Row, Submit

# Ghostwriter Libraries
from ghostwriter.modules.custom_layout_object import SwitchToggle
from ghostwriter.modules.shared import search_tags
from ghostwriter.shepherd.models import Domain, DomainStatus, HealthStatus, ServerStatus
from ghostwriter.shepherd.validators import unicode_domain_name

FILTER_ICON = format_html('<i class="fas fa-filter"></i>')
TAG_ICON = format_html('<i class="fas fa-tag"></i>')


class DomainFilter(django_filters.FilterSet):
    """
    Filter :model:`shepherd.Domain` model for searching.

    **Fields**

    ``domain``
        Case insensitive search of the `name` and `categorization` fields contents
    ``health_status``
        Checkbox choice filter using :model:`shepherd.HealthStatus`
    ``domain_status``
        Checkbox choice filter using :model:`shepherd.DomainStatus`
    ``tags``
        Search of the `tags` field
    ```exclude_expired```
        Exclude domains with their `expired` field set to `true`
    """

    domain = django_filters.CharFilter(
        method="search_name_and_category",
        label="Domain Name or Category Contains",
        widget=TextInput(
            attrs={
                "placeholder": "Partial Domain Name or Category",
                "autocomplete": "off",
                "data-1p-ignore": "true",
            }
        ),
    )
    tags = django_filters.CharFilter(
        method="search_tags",
        label="Domain Tags Contain",
        widget=TextInput(
            attrs={
                "placeholder": "Domain Tag",
                "autocomplete": "off",
                "data-1p-ignore": "true",
            }
        ),
    )
    health_status = django_filters.ModelMultipleChoiceFilter(
        queryset=HealthStatus.objects.all(),
        widget=forms.CheckboxSelectMultiple,
        label="",
    )
    domain_status = django_filters.ModelMultipleChoiceFilter(
        queryset=DomainStatus.objects.all(),
        widget=forms.CheckboxSelectMultiple,
        label="",
    )
    exclude_expired = django_filters.BooleanFilter(
        label="Hide expired domains",
        widget=forms.CheckboxInput,
        method="filter_expired",
    )

    class Meta:
        model = Domain
        fields = ["health_status", "domain_status"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = "get"
        self.helper.form_show_labels = True

        # Determine active state from session (default to False if not available)
        is_active = False
        if self.request and hasattr(self.request, "session"):
            filter_data = self.request.session.get("filter", {})
            is_active = filter_data.get("sticky", False)

        # Layout the form for Bootstrap
        self.helper.layout = Layout(
            Accordion(
                AccordionGroup(
                    "Domain Filters",
                    Div(
                        Row(
                            Column(
                                PrependedText("domain", FILTER_ICON),
                                css_class="col-md-6",
                            ),
                            Column(
                                PrependedText("tags", TAG_ICON),
                                css_class="col-md-6 mb-0",
                            ),
                            css_class="row g-3",
                        ),
                        HTML(
                            """
                            <label for="div_id_domain_status" class="mt-3">Inventory Status</label>
                            """
                        ),
                        Row(
                             Column(
                                 InlineCheckboxes("domain_status"),
                             ),
                            css_class="row g-3",
                        ),
                        HTML(
                          """
                          <label for="div_id_health_status" class="mt-3">Health Status</label>
                          """
                        ),
                        Row(
                            Column(InlineCheckboxes("health_status")),
                            css_class="row g-3",
                        ),
                        HTML('<input type="hidden" name="exclude_expired" value="false">'),
                        SwitchToggle("exclude_expired", wrapper_class="mt-3"),
                        ButtonHolder(
                            Submit("submit_btn", "Filter", css_class="btn btn-primary"),
                            HTML(
                                """
                                <a class="btn btn-outline-secondary" role="button" href="{%  url 'shepherd:domains' %}">Reset</a>
                                """
                            ),
                            css_class="library-filter-actions mt-1",
                        ),
                    ),
                    active=is_active,
                    template="accordion_group.html",
                ),
                css_class="justify-content-center",
            ),
        )

    def search_tags(self, queryset, name, value):
        """Filter domains by tags."""
        return search_tags(queryset, value)

    def filter_expired(self, queryset, name, value):
        """Filter domains by their `expired` field."""
        return queryset.active() if value else queryset

    def search_name_and_category(self, queryset, name, value):
        """
        Search for a value that appears in either the :model:`shepherd.Domain` `name` and `categorization` fields.
        """
        term = normalize("NFC", value).casefold()
        # Punycode encodes complete labels, so encoding a partial query cannot reproduce a substring.
        idn_names = (
            queryset.filter(name__regex=r"(^|[.])xn--")
            .prefetch_related(None)
            .order_by()
            .values_list("pk", "name")
        )
        unicode_matches = [
            pk for pk, stored_name in idn_names.iterator() if term in unicode_domain_name(stored_name).casefold()
        ]
        return queryset.filter(
            Q(name__icontains=value) | Q(categorization__icontains=value) | Q(pk__in=unicode_matches)
        ).order_by("name")


class ServerFilter(django_filters.FilterSet):
    """
    Filter :model:`shepherd.StaticServer` model for searching.

    **Fields**

    ``server``
        Case insensitive search of the `ip_address` and `name` fields tied to
        :model:`shepherd.StaticServer` and :model:`shepherd.AuxServerAddress`
    ``server_status``
        Checkbox choice filter using :model:`shepherd.ServerStatus`
    ``tags``
        Search of the `tags` field
    """

    server = django_filters.CharFilter(
        method="search_name_and_address",
        label="IP Address or Hostname Contains",
        widget=TextInput(
            attrs={
                "placeholder": "Partial IP Address or Hostname",
                "autocomplete": "off",
                "data-1p-ignore": "true",
            }
        ),
    )
    tags = django_filters.CharFilter(
        method="search_tags",
        label="Server Tags Contain",
        widget=TextInput(
            attrs={
                "placeholder": "Server Tag",
                "autocomplete": "off",
                "data-1p-ignore": "true",
            }
        ),
    )
    server_status = django_filters.ModelMultipleChoiceFilter(
        queryset=ServerStatus.objects.all(),
        widget=forms.CheckboxSelectMultiple,
        label="",
    )

    class Meta:
        model = Domain
        fields = ["server_status"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_method = "get"
        self.helper.form_show_labels = True

        # Determine active state from session (default to False if not available)
        is_active = False
        if self.request and hasattr(self.request, "session"):
            filter_data = self.request.session.get("filter", {})
            is_active = filter_data.get("sticky", False)

        # Layout the form for Bootstrap
        self.helper.layout = Layout(
            Accordion(
                AccordionGroup(
                    "Server Filters",
                    Div(
                        Row(
                            Column(
                                PrependedText("server", FILTER_ICON),
                                css_class="col-md-6 mb-0",
                            ),
                            Column(
                                PrependedText("tags", TAG_ICON),
                                css_class="col-md-6 mb-0",
                            ),
                            css_class="row g-3",
                        ),
                        HTML(
                            """
                            <label for="div_id_server_status" class="mt-3">Server Status</label>
                            """
                        ),
                        Row(
                            Column(
                                InlineCheckboxes("server_status"),
                            ),
                            css_class="row g-3",
                        ),
                        ButtonHolder(
                            Submit("submit_btn", "Filter", css_class="btn btn-primary"),
                            HTML(
                                """
                                <a class="btn btn-outline-secondary" role="button" href="{%  url 'shepherd:servers' %}">Reset</a>
                                """
                            ),
                            css_class="library-filter-actions mt-1",
                        ),
                    ),
                    active=is_active,
                    template="accordion_group.html",
                ),
                css_class="justify-content-center",
            ),
        )

    def search_tags(self, queryset, name, value):
        """Filter servers by tags."""
        return search_tags(queryset, value)

    def search_name_and_address(self, queryset, name, value):
        """
        Search for a value that appears in either the :model:`shepherd.StaticServer` `name` and `ip_address` fields
        or the :model:`shepherd.AuxServerAddress` `ip_address` field.
        """
        return queryset.filter(
            Q(ip_address__icontains=value) | Q(name__icontains=value) | Q(auxserveraddress__ip_address__icontains=value)
        )
