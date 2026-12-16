"""This contains customizations for displaying the Users application models in the admin panel."""

# Django Imports
from django.contrib import admin
from django.contrib.admin.widgets import AdminFileWidget
from django.contrib.auth import admin as auth_admin
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AdminUserCreationForm
from django.contrib.auth.models import Group
from django.contrib.sessions.models import Session
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

# 3rd Party Libraries
from django_otp.plugins.otp_static.models import StaticDevice
from django_otp.plugins.otp_totp.models import TOTPDevice

# Ghostwriter Libraries
from ghostwriter.home.models import UserProfile
from ghostwriter.users.forms import GroupAdminForm

User = get_user_model()

# Retain the legacy allauth_2fa devices for migration, but direct administrators
# to allauth.mfa authenticators when managing current MFA enrollment.
for legacy_device_model in (TOTPDevice, StaticDevice):
    if admin.site.is_registered(legacy_device_model):
        admin.site.unregister(legacy_device_model)


class SessionAdmin(admin.ModelAdmin):
    def _session_data(self, obj):
        return obj.get_decoded()

    list_display = ["session_key", "_session_data", "expire_date"]


admin.site.register(Session, SessionAdmin)


class AdminAvatarWidget(AdminFileWidget):
    template_name = "users/admin_avatar_widget.html"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        if context["widget"]["is_initial"]:
            context["widget"]["avatar_url"] = reverse("users:avatar_download", args=[value.instance.user.username])
        return context


class AdminProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    verbose_name_plural = "User profiles"

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "avatar":
            kwargs["widget"] = AdminAvatarWidget
        return super().formfield_for_dbfield(db_field, request, **kwargs)


class UserAdminAddForm(AdminUserCreationForm):
    avatar = UserProfile._meta.get_field("avatar").formfield()


class UserAdmin(auth_admin.UserAdmin):
    add_form = UserAdminAddForm
    list_display = (
        "name",
        "username",
        "email",
        "role",
        "require_mfa",
        "last_login",
        "is_active",
    )
    list_filter = ("role",)
    fieldsets = (
        (_("User Information"), {"fields": ("username", "password", "require_mfa")}),
        (_("Personal Information"), {"fields": ("name", "email", "report_email", "phone", "timezone")}),
        (
            _("User Permissions"),
            {
                "fields": (
                    "role",
                    "is_active",
                    "is_staff",
                    "is_superuser",
                ),
            },
        ),
        (
            _("Permission Augmentation"),
            {
                "fields": (
                    "enable_finding_create",
                    "enable_finding_edit",
                    "enable_finding_delete",
                    "enable_observation_create",
                    "enable_observation_edit",
                    "enable_observation_delete",
                    "enable_template_management",
                ),
            },
        ),
        (_("Important Dates"), {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("username", "password1", "password2", "avatar"),
            },
        ),
    )
    search_fields = ("username", "name", "email")
    list_editable = (
        "is_active",
        "require_mfa",
    )
    list_display_links = ("name", "username", "email")
    inlines = (AdminProfileInline,)

    def get_inlines(self, request, obj=None):
        # The post-save signal creates the profile when the user is added
        return super().get_inlines(request, obj) if obj is not None else ()

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if not change and (avatar := form.cleaned_data.get("avatar")):
            profile = form.instance.userprofile
            profile.avatar = avatar
            profile.save(update_fields=["avatar"])


admin.site.register(User, UserAdmin)

# Unregister the original Group admin
admin.site.unregister(Group)


class GroupAdmin(admin.ModelAdmin):
    form = GroupAdminForm
    filter_horizontal = ["permissions"]


# Register the new Group ModelAdmin
admin.site.register(Group, GroupAdmin)
