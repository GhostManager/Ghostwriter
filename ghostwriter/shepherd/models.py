"""This contains all the database models for the Shepherd application."""

# Standard Libraries
import datetime
from datetime import date

# Django Imports
from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

# 3rd Party Libraries
from taggit.managers import TaggableManager

# Ghostwriter Libraries
from ghostwriter.shepherd.validators import (
    CANONICAL_DOMAIN_PATTERN,
    validate_inventory_domain_name,
    validate_inventory_server_name,
)


class HealthStatus(models.Model):
    """
    Stores an individual health status.
    """

    health_status = models.CharField(
        max_length=255,
        unique=True,
        help_text="Health status type (e.g. Healthy, Burned)",
    )

    def count_status(self):
        """
        Count and return the number of :model:`shepherd.Domain` associated with
        an instance.
        """
        return Domain.objects.filter(health_status=self).count()

    count = property(count_status)

    class Meta:
        ordering = ["health_status"]
        verbose_name = "Health status"
        verbose_name_plural = "Health status"

    def __str__(self):
        return self.health_status


class DomainStatus(models.Model):
    """
    Stores an individual domain status.
    """

    domain_status = models.CharField(max_length=255, unique=True, help_text="Domain status type (e.g. Available)")

    def count_status(self):
        """
        Count and return the number of :model:`shepherd.Domain` associated with
        an instance.
        """
        return Domain.objects.filter(domain_status=self).count()

    count = property(count_status)

    class Meta:
        ordering = ["domain_status"]
        verbose_name = "Domain status"
        verbose_name_plural = "Domain status"

    def __str__(self):
        return self.domain_status


class WhoisStatus(models.Model):
    """
    Stores an individual Whois status.
    """

    whois_status = models.CharField(
        max_length=255,
        unique=True,
        help_text="WHOIS privacy status (e.g. Enabled, Disabled)",
    )

    def count_status(self):
        """
        Count and return the number of :model:`shepherd.Domain` associated with
        an instance.
        """
        return Domain.objects.filter(whois_status=self).count()

    count = property(count_status)

    class Meta:
        ordering = ["whois_status"]
        verbose_name = "WHOIS status"
        verbose_name_plural = "WHOIS status"

    def __str__(self):
        return self.whois_status


class ActivityType(models.Model):
    """
    Stores an individual activity type.
    """

    activity = models.CharField(
        max_length=255,
        unique=True,
        help_text="Reason for the use of the asset (e.g. C2, Phishing)",
    )

    class Meta:
        ordering = ["activity"]
        verbose_name = "Activity type"
        verbose_name_plural = "Activity types"

    def __str__(self):
        return self.activity


class DomainQuerySet(models.QuerySet):
    @staticmethod
    def expiration_filter():
        """Filter domains marked as expired or expiring today based on their expiration date."""
        return Q(expired=True) | Q(expiration__lt=date.today())

    def expired(self):
        """Return only domains that are marked as expired or are expiring today."""
        return self.filter(self.expiration_filter())

    def active(self):
        """Exclude domains with `expired` set to `true`."""
        return self.exclude(self.expiration_filter())

    def due_for_virustotal(self):
        """Exclude domains on cooldown for VirusTotal look-ups."""
        return self.active().exclude(virustotal_retry_after__gt=date.today())


class DomainManager(models.Manager.from_queryset(DomainQuerySet)):
    def get_by_natural_key(self, name):
        return self.get(name=name)


class Domain(models.Model):
    """
    Stores an individual domain, related to :model:`shepherd.WhoisStatus`,
    :model:`shepherd.HealthStatus`, :model:`shepherd.DomainStatus`,
    and :model:`users.User`.
    """

    name = models.CharField(
        "Name",
        max_length=255,
        unique=True,
        validators=[validate_inventory_domain_name],
        help_text="Enter the domain name",
    )
    registrar = models.CharField(
        "Registrar",
        max_length=255,
        default="",
        blank=True,
        help_text="Enter the name of the registrar where this domain is registered",
    )
    dns = models.JSONField(
        "DNS Records",
        null=True,
        blank=True,
        help_text="Domain's DNS records in JSON format - e.g., `{'mx': 'record', 'a': 'record',}`",
    )
    creation = models.DateField("Purchase Date", help_text="Select the date the domain was purchased")
    expiration = models.DateField("Expiration Date", help_text="Select the date the domain will expire")
    description = models.TextField(
        "Description",
        default="",
        blank=True,
        help_text="Use this area to provide notes and thoughts behind its purchase and intended use",
    )

    # Domain health tracking and VirusTotal data
    last_health_check = models.DateField(
        "Last Health Check",
        help_text="The date and time of the latest health check for this domain name",
        blank=True,
        null=True,
    )
    virustotal_retry_after = models.DateField(null=True, editable=False)
    virustotal_review_revision = models.PositiveBigIntegerField(default=0, db_default=0, editable=False)
    vt_permalink = models.CharField(
        "VirusTotal Permalink",
        max_length=255,
        default="",
        blank=True,
        help_text="VirusTotal's permalink for scan results of this domain",
    )
    virustotal_tags = models.JSONField("VirusTotal Tags", default=list, db_default=[], blank=True, editable=False)
    categorization = models.JSONField(
        "Categorization",
        null=True,
        blank=True,
        help_text="Categories applied to this domain in JSON format - e.g., `{'source': 'category',}`",
    )
    burned_explanation = models.TextField(
        "Health Explanation",
        default="",
        blank=True,
        help_text="Provide details such as how the domain was detected, why it was blacklisted for spam, if it was flagged with a bad category, etc.",
    )
    virustotal_burned = models.BooleanField(default=False, db_default=False, editable=False)
    virustotal_recovery = models.BooleanField(
        "VirusTotal recovery",
        default=False,
        db_default=False,
        help_text="Choose when a clean VirusTotal report can restore Questionable or Burned health to Healthy.",
    )

    # Registrar-reported lock that blocks checkout and DNS
    registrar_locked = models.BooleanField(default=False, db_default=False, editable=False)

    # Boolean values for back-end use
    auto_renew = models.BooleanField(
        "Auto Renew",
        default=True,
        help_text="Whether or not the domain is set to renew automatically with the registrar",
    )
    expired = models.BooleanField(
        "Expiration Status",
        default=False,
        help_text="Whether or not the domain registration has expired",
    )
    reset_dns = models.BooleanField(
        "Reset DNS",
        default=True,
        help_text="Reset DNS records (if possible) after this domain is used",
    )

    tags = TaggableManager(blank=True)
    extra_fields = models.JSONField(default=dict)
    # Foreign Keys
    whois_status = models.ForeignKey(
        "WhoisStatus",
        on_delete=models.PROTECT,
        default=1,
        help_text="The domain's WHOIS privacy status - you want this to be Enabled with your registrar",
    )
    health_status = models.ForeignKey(
        "HealthStatus",
        on_delete=models.PROTECT,
        default=1,
        help_text="The domain's current health status - set to Healthy if you are not sure and assumed the domain is ready to be used",
    )
    domain_status = models.ForeignKey(
        "DomainStatus",
        on_delete=models.PROTECT,
        default=1,
        help_text="The domain's current status - set to Available in most cases, or set to Reserved if it should not be used yet",
    )
    last_used_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The last user to checkout this domain",
    )

    objects = DomainManager()

    class Meta:
        ordering = ["health_status", "name", "expiration"]
        verbose_name = "Domain"
        verbose_name_plural = "Domains"
        constraints = [
            models.CheckConstraint(
                condition=Q(name__regex=CANONICAL_DOMAIN_PATTERN),
                name="shepherd_domain_canonical_name",
            ),
        ]

    def natural_key(self):  # pragma: no cover
        return self.name

    def get_absolute_url(self):
        return reverse("shepherd:domain_detail", args=[str(self.id)])

    def clean(self, *args, **kwargs):
        if self.name:
            try:
                self.name = validate_inventory_domain_name.canonicalize(self.name.replace(" ", ""))
            except ValidationError as error:
                raise ValidationError({"name": error}) from error
        super().clean(*args, **kwargs)

        self.validate_registration_dates()

    def validate_registration_dates(self):
        """Reject an expiration date before the purchase date."""
        # The pre-save signal also calls clean() with unconverted date strings.
        creation = self._meta.get_field("creation").to_python(self.creation)
        expiration = self._meta.get_field("expiration").to_python(self.expiration)
        if creation and expiration and expiration < creation:
            raise ValidationError(_("The provided expiration date comes before the purchase date."), code="invalid_date")

    @property
    def virustotal_retry_pending(self):
        """
        Returns is the domain is on cooldown due to a past look-up issue (e.g., VirusTotal returned a 404).
        """
        return self.virustotal_retry_after is not None and self.virustotal_retry_after > date.today()

    @property
    def burned_by_virustotal(self):
        """Whether VirusTotal owns the domain's current burn decision."""
        return self.virustotal_burned and getattr(self.health_status, "health_status", None) == "Burned"

    @property
    def can_recover_with_virustotal(self):
        """Determine if automation is allowed to recover a domain to `Healthy`."""
        return self.virustotal_recovery and getattr(self.health_status, "health_status", None) in (
            "Questionable",
            "Burned",
        )

    def get_domain_age(self):
        """
        Calculate the domain's age based on the current date and the instance's ``creation`` value.
        """
        if self.is_expired() and self.expiration < date.today():
            time_delta = self.expiration - self.creation
        else:
            time_delta = date.today() - self.creation
        return time_delta.days

    def get_domain_age_display(self):
        """Return the domain's age as compact, human-readable elapsed time."""
        age_in_days = self.get_domain_age()
        years, remaining_days = divmod(age_in_days, 365)

        if not years:
            return f"{remaining_days} day{'s' if remaining_days != 1 else ''}"

        year_label = "year" if years == 1 else "years"
        if not remaining_days:
            return f"{years} {year_label}"

        day_label = "day" if remaining_days == 1 else "days"
        return f"{years} {year_label}, {remaining_days} {day_label}"

    def is_expired(self):
        """Check the recorded registrar state and the current expiration date."""
        return self.expired or self.expired_by_date()

    def expired_by_date(self):
        return self.expiration < date.today()

    def should_mark_expired(self, *, expiration_changed=False):
        """Preserve recorded expiration unless the date changes, and flag overdue manual renewals."""
        return (self.expired and not expiration_changed) or (not self.auto_renew and self.expired_by_date())

    @property
    def can_checkout(self):
        return (
            not self.is_expired()
            and not self.registrar_locked
            and getattr(self.domain_status, "domain_status", None) == "Available"
        )

    def latest_checkout(self, *, for_update=False):
        """Return the most recently created checkout, optionally locking it for release."""
        history = self.history_set.order_by("-pk")
        if for_update:
            history = history.select_for_update()
        return history.first()

    def current_checkout(self):
        """Return the current for an Unavailable domain."""
        if getattr(self.domain_status, "domain_status", None) != "Unavailable":
            return None
        checkout = self.latest_checkout()
        if checkout and checkout.end_date >= date.today():
            return checkout
        return None

    def is_expiring_soon(self):
        """
        Check if the domain's expiration DateField value is in the near future.
        """
        return not self.auto_renew and self.may_expire_soon()

    def may_expire_soon(self):
        """
        Check if the domain's expiration DateField value is in the near future, ignoring `auto_renew` status.
        """
        delta = date.today() + datetime.timedelta(days=30)
        return not self.is_expired() and self.expiration <= delta

    def __str__(self):
        return f"{self.name} ({self.health_status})"


class History(models.Model):
    """
    Stores an individual domain checkout, related to :model:`rolodex.Client`,
    :model:`users.User`, :model:`rolodex.Project`, :model:`shepherd.ActivityType`,
    and :model:`shepherd.Domain`.
    """

    start_date = models.DateField("Start Date", help_text="Select the start date of the project")
    end_date = models.DateField("End Date", help_text="Select the end date of the project")
    description = models.TextField(
        "Description",
        default="",
        blank=True,
        help_text="Use this area to provide project-related notes, such as how the domain will be used/how it worked out",
    )
    # Foreign Keys
    domain = models.ForeignKey(
        "Domain",
        on_delete=models.CASCADE,
        null=False,
        help_text="Select the domain you wish to check-out",
    )
    client = models.ForeignKey(
        "rolodex.Client",
        on_delete=models.CASCADE,
        null=False,
        help_text="Select the client associated with this checkout",
    )
    project = models.ForeignKey(
        "rolodex.Project",
        on_delete=models.CASCADE,
        help_text="Select the project associated with the checkout - this field will populate after you select a client above",
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Select the user checking out this domain",
    )
    activity_type = models.ForeignKey(
        "ActivityType",
        on_delete=models.PROTECT,
        null=False,
        help_text="Select the intended use of this domain",
    )

    class Meta:
        ordering = ["client", "domain", "activity_type", "start_date"]
        verbose_name = "Domain history"
        verbose_name_plural = "Domain history"
        constraints = [
            models.CheckConstraint(
                condition=Q(start_date__lte=models.F("end_date")),
                name="shepherd_history_ordered_dates",
            ),
        ]

    def get_absolute_url(self):
        return reverse("shepherd:history_update", args=[str(self.id)])

    def __str__(self):
        return f"{self.project} : {self.domain.name}"

    def has_started(self):
        """Return if the checkout hs started or is in the future."""
        return self.start_date <= date.today()

    def will_be_released(self):
        """
        Test if the instance's end_date DateField value is within the next 24-48 hours.
        """
        return self.end_date <= date.today() + datetime.timedelta(days=1)


class ServerStatus(models.Model):
    """
    Stores an individual server status.
    """

    server_status = models.CharField(max_length=255, unique=True, help_text="Server status (e.g. Available)")

    def count_status(self):
        """
        Count and return the number of :model:`shepherd.StaticServer` associated with
        an instance.
        """
        return StaticServer.objects.filter(server_status=self).count()

    count = property(count_status)

    class Meta:
        ordering = ["server_status"]
        verbose_name = "Server status"
        verbose_name_plural = "Server status"

    def __str__(self):
        return self.server_status


class ServerProvider(models.Model):
    """
    Stores an individual server provider.
    """

    server_provider = models.CharField(
        max_length=255,
        unique=True,
        help_text="Name of the server provider (e.g. Amazon Web Services, Azure)",
    )

    def count_provider(self):
        """
        Count and return the number of :model:`shepherd.StaticServer` associated with
        an instance.
        """
        return StaticServer.objects.filter(server_provider=self).count()

    count = property(count_provider)

    class Meta:
        ordering = ["server_provider"]
        verbose_name = "Server provider"
        verbose_name_plural = "Server providers"

    def __str__(self):
        return self.server_provider


class StaticServer(models.Model):
    """
    Stores an individual static server, related to :model:`users.User`,
    :model:`shepherd.ServerProvider`, and :model:`shepherd.ServerStatus`.
    """

    ip_address = models.GenericIPAddressField(
        "IP Address",
        max_length=255,
        unique=True,
        help_text="Enter the server's static IP address",
    )
    description = models.TextField(
        "Description",
        default="",
        blank=True,
        help_text="Use this area to provide server-related notes, such as its designated use or how it can be used",
    )
    name = models.CharField(
        "Name",
        max_length=255,
        default="",
        blank=True,
        validators=[validate_inventory_server_name],
        help_text="Enter the server's name (typically hostname)",
    )
    tags = TaggableManager(blank=True)
    extra_fields = models.JSONField(default=dict)
    # Foreign Keys
    server_status = models.ForeignKey(
        ServerStatus,
        on_delete=models.PROTECT,
        null=True,
        help_text="Enter the server's current status - typically Available unless it needs to be set aside immediately upon creation",
    )
    server_provider = models.ForeignKey(
        ServerProvider,
        on_delete=models.PROTECT,
        null=True,
        help_text="Select the service provider for this server",
    )
    last_used_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["server_status", "server_provider", "ip_address"]
        verbose_name = "Static server"
        verbose_name_plural = "Static servers"

    def get_absolute_url(self):
        return reverse("shepherd:server_detail", args=[str(self.id)])

    @property
    def can_checkout(self):
        return getattr(self.server_status, "server_status", None) == "Available"

    def has_active_checkout(self):
        if getattr(self.server_status, "server_status", None) != "Unavailable":
            return False
        latest = self.latest_checkout()
        return latest is not None and latest.end_date >= date.today()

    def latest_checkout(self, *, for_update=False):
        """Return the most recently created checkout, optionally locking it for release."""
        history = self.serverhistory_set.order_by("-pk")
        if for_update:
            history = history.select_for_update()
        return history.first()

    def __str__(self):
        return f"{self.ip_address} ({self.name}) [{self.server_provider}]"


class ServerRole(models.Model):
    """
    Stores an individual server role.
    """

    server_role = models.CharField(
        max_length=255,
        unique=True,
        help_text="A role for applied to the use of a server (e.g. Payload Delivery, Redirector)",
    )

    class Meta:
        ordering = ["server_role"]
        verbose_name = "Server role"
        verbose_name_plural = "Server roles"

    def __str__(self):
        return self.server_role


class ServerHistory(models.Model):
    """
    Stores an individual server checkout, related to :model:`rolodex.Project`,
    :model:`shepherd.ActivityType`, :model:`shepherd.StaticServer`,
    :model:`rolodex.Client`, :model:`users.User`, and :model:`shepherd.ServerRole`.
    """

    start_date = models.DateField("Start Date", help_text="Select the start date of the project")
    end_date = models.DateField("End Date", help_text="Select the end date of the project")
    description = models.TextField(
        "Description",
        default="",
        blank=True,
        help_text="Use this area to provide project-related notes, such as how the server/IP will be used",
    )
    # Foreign Keys
    server = models.ForeignKey(
        "StaticServer",
        on_delete=models.CASCADE,
        null=False,
        help_text="Select the server being checked out",
    )
    client = models.ForeignKey(
        "rolodex.Client",
        on_delete=models.CASCADE,
        null=False,
        help_text="Select the client associated with the checkout",
    )
    project = models.ForeignKey(
        "rolodex.Project",
        on_delete=models.CASCADE,
        help_text="Select the project associated with the checkout - this field will populate after you select a client above",
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Select the user associated with this checkout",
    )
    server_role = models.ForeignKey(
        "ServerRole",
        on_delete=models.PROTECT,
        null=False,
        help_text="Select the intended role the server will play",
    )
    activity_type = models.ForeignKey(
        "ActivityType",
        on_delete=models.PROTECT,
        null=False,
        help_text="Select the intended activity to be performed by the server",
    )

    class Meta:
        ordering = ["client", "server"]
        verbose_name = "Server history"
        verbose_name_plural = "Server history"
        constraints = [
            models.CheckConstraint(
                condition=Q(start_date__lte=models.F("end_date")),
                name="shepherd_serverhistory_ordered_dates",
            ),
        ]

    def get_absolute_url(self):
        return reverse("shepherd:server_history_update", args=[str(self.id)])

    def has_started(self):
        return self.start_date <= date.today()

    def __str__(self):
        return f"{self.server.ip_address} ({self.server.name}) [{self.activity_type.activity}]"

    @property
    def ip_address(self):
        """
        Return the ``ip_address`` field's value for the instance.
        """
        return self.server.ip_address

    @property
    def server_name(self):
        """
        Return the ``name`` field's value for the instance.
        """
        return self.server.name

    def will_be_released(self):
        """
        Test if the instance's ``end_date`` DateField value is within the next 24-48 hours.
        """
        return self.end_date <= date.today() + datetime.timedelta(days=1)


class TransientServer(models.Model):
    """
    Stores an individual temporary virtual private server, related to
    :model:`rolodex.Project`, :model:`shepherd.ActivityType`,
    :model:`shepherd.ServerProvider`, :model:`rolodex.Client`, :model:`users.User`, and
    :model:`shepherd.ServerRole`.
    """

    ip_address = models.GenericIPAddressField(
        "IP Address",
        max_length=255,
        unique=False,
        help_text="Enter the server IP address",
    )
    aux_address = ArrayField(
        models.GenericIPAddressField(
            "Auxiliary IP Address",
            max_length=255,
            unique=False,
            blank=True,
            null=True,
            help_text="Enter additional IP addresses",
        ),
        default=list,
        size=5,
        blank=True,
        null=True,
        help_text="Enter a comma-separated list of IP addresses",
    )
    name = models.CharField(
        "Name",
        max_length=255,
        default="",
        blank=True,
        help_text="Enter the server's name (typically hostname)",
    )
    description = models.TextField(
        "Description",
        default="",
        blank=True,
        help_text="Use this area to provide project-related notes, such as how the server will be used",
    )
    # Foreign Keys
    project = models.ForeignKey(
        "rolodex.Project",
        on_delete=models.CASCADE,
        null=True,
        help_text="Select the project associated with this server",
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Select the user who added this server",
    )
    server_provider = models.ForeignKey(
        "ServerProvider",
        on_delete=models.PROTECT,
        null=True,
        help_text="Select the service provider for this server",
    )
    server_role = models.ForeignKey(
        "ServerRole",
        on_delete=models.PROTECT,
        null=False,
        help_text="Select the role this VPS will play",
    )
    activity_type = models.ForeignKey(
        "ActivityType",
        on_delete=models.PROTECT,
        null=False,
        help_text="Select how this VPS will be used",
    )

    class Meta:
        ordering = ["project", "server_provider", "ip_address", "server_role", "name"]
        verbose_name = "Virtual private server"
        verbose_name_plural = "Virtual private servers"

    def __str__(self):
        return f"{self.ip_address} ({self.name}) [{self.server_provider}]"


class DomainServerConnection(models.Model):
    """
    Stores an individual link between one :model:`shepherd.Domain` and one
    :model:`shepherd.StaticServer` or :model:`shepherd.TransientServer`.

    Each link is associated with one :model:`rolodex.Project`.
    """

    endpoint = models.CharField(
        "CDN Endpoint",
        max_length=255,
        default="",
        blank=True,
        help_text="The CDN endpoint used with this link, if any",
    )
    subdomain = models.CharField(
        "Subdomain",
        max_length=255,
        blank=True,
        default="*",
        help_text="The subdomain used for this domain record",
    )
    project = models.ForeignKey("rolodex.Project", on_delete=models.CASCADE)
    domain = models.ForeignKey(
        "History",
        on_delete=models.CASCADE,
        help_text="Select the domain to link to one of the servers provisioned for this project",
    )
    static_server = models.ForeignKey("ServerHistory", on_delete=models.CASCADE, null=True, blank=True)
    transient_server = models.ForeignKey("TransientServer", on_delete=models.CASCADE, null=True, blank=True)

    class Meta:
        ordering = ["project", "domain"]
        verbose_name = "Domain and server record"
        verbose_name_plural = "Domain and server records"

        constraints = [
            models.CheckConstraint(
                condition=(Q(static_server__isnull=False) & Q(transient_server__isnull=True))
                | (Q(static_server__isnull=True) & Q(transient_server__isnull=False)),
                name="only_one_server",
            )
        ]

    def clean(self):
        if self.static_server and self.transient_server:
            raise ValidationError(_("Only one server can be selected per entry"), code="invalid_selection")

    @property
    def domain_name(self):
        """
        Return the ``name`` field's value for the instance.
        """
        return self.domain.domain.name

    def __str__(self):
        # Only one server will be set so this adds nothing to something
        server = f"{self.static_server}{self.transient_server}"
        return f"{self.subdomain}.{self.domain} used with {server}"


class DomainNote(models.Model):
    """
    Stores an individual domain note, related to :model:`shepherd.Domain` and :model:`users.User`.
    """

    timestamp = models.DateField("Timestamp", auto_now_add=True, help_text="Creation timestamp")
    note = models.TextField(
        "Notes",
        default="",
        blank=True,
        help_text="Use this area to add a note to this domain",
    )
    # Foreign Keys
    domain = models.ForeignKey(Domain, on_delete=models.CASCADE, null=False)
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["domain", "-timestamp"]
        verbose_name = "Domain note"
        verbose_name_plural = "Domain notes"

    def __str__(self):
        return f"{self.domain} {self.timestamp}: {self.note}"


class ServerNote(models.Model):
    """
    Stores an individual server note, related to :model:`shepherd.StaticServer` and :model:`users.User`.
    """

    timestamp = models.DateField("Timestamp", auto_now_add=True, help_text="Creation timestamp")
    note = models.TextField(
        "Notes",
        default="",
        blank=True,
        help_text="Use this area to add a note to this server",
    )
    # Foreign Keys
    server = models.ForeignKey("StaticServer", on_delete=models.CASCADE, null=False)
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["server", "-timestamp"]
        verbose_name = "Server note"
        verbose_name_plural = "Server notes"

    def __str__(self):
        return f"{self.server} {self.timestamp}: {self.note}"


class AuxServerAddress(models.Model):
    """
    Stores an individual auxiliary IP address, related to :model:`shepherd.StaticServer`.
    """

    ip_address = models.GenericIPAddressField(
        "IP Address",
        max_length=255,
        null=True,
        blank=True,
        help_text="Enter the auxiliary IP address for the server",
    )
    primary = models.BooleanField(
        "Primary Address",
        default=False,
        help_text="Mark the address as the server's primary address",
    )
    # Foreign Keys
    static_server = models.ForeignKey(StaticServer, on_delete=models.CASCADE, null=False)

    class Meta:
        ordering = ["static_server", "ip_address"]
        verbose_name = "Auxiliary IP address"
        verbose_name_plural = "Auxiliary IP addresses"

    def __str__(self):
        return f"{self.ip_address}"
