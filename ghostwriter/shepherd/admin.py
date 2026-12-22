"""This contains customizations for displaying the Shepherd application models in the admin panel."""

# Django Imports
from django import forms
from django.contrib import admin
from django.db import transaction

# 3rd Party Libraries
from import_export.admin import ImportExportModelAdmin

from ghostwriter.shepherd.models import (
    ActivityType,
    AuxServerAddress,
    Domain,
    DomainNote,
    DomainServerConnection,
    DomainStatus,
    HealthStatus,
    History,
    ServerHistory,
    ServerNote,
    ServerProvider,
    ServerRole,
    ServerStatus,
    StaticServer,
    TransientServer,
    WhoisStatus,
)
from ghostwriter.shepherd.resources import DomainResource, StaticServerResource


def enable_dns_resets(modeladmin, request, queryset):
    queryset.update(reset_dns=True)


enable_dns_resets.short_description = "Enable DNS resets for selected Domains"


def disable_dns_resets(modeladmin, request, queryset):
    queryset.update(reset_dns=False)


disable_dns_resets.short_description = "Disable DNS resets for selected Domains"


@admin.register(ActivityType)
class ActivityTypeAdmin(admin.ModelAdmin):
    pass


@admin.register(AuxServerAddress)
class AuxServerAddressAdmin(admin.ModelAdmin):
    list_display = ("primary", "ip_address", "static_server")
    list_filter = ("primary",)
    list_display_links = ("ip_address",)


@admin.register(DomainServerConnection)
class DomainServerConnectionAdmin(admin.ModelAdmin):
    list_display = (
        "subdomain",
        "domain_name",
        "endpoint",
        "static_server",
        "transient_server",
    )
    list_display_links = ("subdomain", "domain_name", "endpoint")
    fieldsets = (
        (
            "Domain Information",
            {"fields": ("domain", "subdomain", "endpoint")},
        ),
        (
            "Server Connection",
            {"fields": ("static_server", "transient_server")},
        ),
    )


class CheckoutAdminForm(forms.ModelForm):
    def clean(self):
        data = super().clean()
        client = data.get("client")
        project = data.get("project")
        if client and project and client.pk != project.client_id:
            self.add_error("client", "Select the client that owns this project.")
        return data


@admin.register(History)
class HistoryAdmin(admin.ModelAdmin):
    form = CheckoutAdminForm
    list_display = ("domain", "client", "activity_type", "start_date", "end_date")
    list_filter = ("activity_type", "client")
    list_display_links = ("domain", "client")
    fieldsets = (
        (
            "Domain Checkout Information",
            {"fields": ("domain", "client", "project")},
        ),
        (
            "Domain Use Information",
            {"fields": ("operator", "activity_type", "start_date", "end_date")},
        ),
        ("Misc", {"fields": ("description",)}),
    )

    def get_readonly_fields(self, request, obj=None):
        return ("domain",) if obj else ()


@admin.register(DomainNote)
class DomainNoteAdmin(admin.ModelAdmin):
    list_display = ("operator", "timestamp", "domain")
    list_filter = ("domain",)
    list_display_links = ("operator", "timestamp", "domain")


@admin.register(DomainStatus)
class DomainStatusAdmin(admin.ModelAdmin):
    pass


@admin.register(Domain)
class DomainAdmin(ImportExportModelAdmin):
    actions = [enable_dns_resets, disable_dns_resets]
    resource_class = DomainResource
    list_display = (
        "domain_status",
        "name",
        "whois_status",
        "health_status",
        "last_health_check",
        "registrar",
        "reset_dns",
        "tag_list",
    )
    list_filter = (
        "domain_status",
        "whois_status",
        "health_status",
        "registrar",
        "auto_renew",
        "reset_dns",
        "tags",
    )
    list_display_links = ("domain_status", "name")
    list_editable = ("reset_dns",)
    readonly_fields = ("last_health_check", "expired")
    fieldsets = (
        (
            "General Information",
            {
                "fields": (
                    "name",
                    "domain_status",
                    "creation",
                    "tags",
                )
            },
        ),
        (
            "Registrar",
            {
                "fields": (
                    "registrar",
                    "expiration",
                    "expired",
                    "auto_renew",
                )
            }
        ),
        (
            "Health Status",
            {
                "fields": (
                    "last_health_check",
                    "whois_status",
                    "health_status",
                    "categorization",
                    "burned_explanation",
                )
            },
        ),
        (
            "VirusTotal",
            {
                "fields": (
                    "virustotal_recovery",
                    "vt_permalink",
                )
            },
        ),
        (
            "DNS Status",
            {
                "fields": (
                    "dns",
                    "reset_dns",
                )
            },
        ),
        ("Misc", {"fields": ("description",)}),
        ("Extras", {"fields": ("extra_fields",)}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("tags")

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return (*fields, "domain_status") if obj and obj.current_checkout() else fields

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        if change:
            requested_status = obj.domain_status_id
            obj.refresh_from_db(
                fields=["domain_status", "registrar_locked", "virustotal_review_revision", "expired"],
                from_queryset=Domain.objects.select_for_update(),
            )
            if "domain_status" in form.changed_data and not obj.current_checkout():
                obj.domain_status_id = requested_status
        if not change or {"expiration", "auto_renew"}.intersection(form.changed_data):
            obj.expired = obj.should_mark_expired(expiration_changed="expiration" in form.changed_data)
        super().save_model(request, obj, form, change)
        if change and "health_status" in form.changed_data and form.cleaned_data["virustotal_recovery"]:
            Domain.objects.filter(pk=obj.pk).update(virustotal_recovery=True)

    def tag_list(self, obj):
        return ", ".join(o.name for o in obj.tags.all())


@admin.register(HealthStatus)
class HealthStatusAdmin(admin.ModelAdmin):
    pass


@admin.register(ServerHistory)
class ServerHistoryRoleAdmin(admin.ModelAdmin):
    form = CheckoutAdminForm
    list_display = (
        "server_name",
        "ip_address",
        "client",
        "activity_type",
        "server_role",
        "start_date",
        "end_date",
    )
    list_filter = ("activity_type", "client")
    list_display_links = ("server_name", "ip_address", "client")
    fieldsets = (
        (
            "Server Checkout Information",
            {"fields": ("server", "client", "project")},
        ),
        (
            "Server Use Information",
            {
                "fields": (
                    "operator",
                    "activity_type",
                    "server_role",
                    "start_date",
                    "end_date",
                )
            },
        ),
        ("Misc", {"fields": ("description",)}),
    )


@admin.register(ServerNote)
class ServerNoteAdmin(admin.ModelAdmin):
    list_display = ("operator", "timestamp", "server")
    list_filter = ("server",)
    list_display_links = ("operator", "timestamp", "server")


@admin.register(ServerProvider)
class ServerProviderRoleAdmin(admin.ModelAdmin):
    pass


@admin.register(ServerRole)
class ServerRoleAdmin(admin.ModelAdmin):
    pass


@admin.register(ServerStatus)
class ServerStatusRoleAdmin(admin.ModelAdmin):
    pass


@admin.register(StaticServer)
class StaticServerAdmin(ImportExportModelAdmin):
    resource_class = StaticServerResource
    list_display = ("name", "ip_address", "server_status", "server_provider")
    list_filter = ("server_status", "server_provider")
    list_display_links = ("name", "ip_address")
    fieldsets = (
        (
            "Basic Server Information",
            {
                "fields": (
                    "ip_address",
                    "name",
                    "server_status",
                    "server_provider",
                    "tags",
                )
            },
        ),
        (
            "Misc",
            {
                "fields": (
                    "last_used_by",
                    "description",
                )
            },
        ),
        ("Extras", {"fields": ("extra_fields",)}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("tags")

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        if change:
            requested_status = obj.server_status_id
            obj.refresh_from_db(fields=["server_status"], from_queryset=StaticServer.objects.select_for_update())
            if "server_status" in form.changed_data and not obj.has_active_checkout():
                obj.server_status_id = requested_status
        super().save_model(request, obj, form, change)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return (*fields, "server_status") if obj and obj.has_active_checkout() else fields

    def tag_list(self, obj):
        return ", ".join(o.name for o in obj.tags.all())


@admin.register(TransientServer)
class TransientServerRoleAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "ip_address",
        "aux_address",
        "server_role",
        "activity_type",
        "server_provider",
    )
    list_filter = ("server_provider", "server_role", "activity_type")
    list_display_links = ("name", "ip_address")
    fieldsets = (
        ("Basic Server Information", {"fields": ("name", "ip_address", "aux_address")}),
        (
            "Server Use Information",
            {"fields": ("server_provider", "server_role", "activity_type", "operator")},
        ),
        ("Misc", {"fields": ("description",)}),
    )


@admin.register(WhoisStatus)
class WhoisStatusAdmin(admin.ModelAdmin):
    pass
