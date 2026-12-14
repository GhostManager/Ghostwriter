"""Validators for user-controlled inventory identifiers."""

# Django Imports
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext_lazy as _

# 3rd Party Libraries
import idna

DOMAIN_NAME_PATTERN = (
    r"\A(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.?\Z"
)
SERVER_NAME_PATTERN = r"\A(?:[A-Za-z0-9](?:[A-Za-z0-9._-]{0,253}[A-Za-z0-9])?)?\Z"


@deconstructible
class IDNADomainNameValidator(RegexValidator):
    """Validate a domain after converting its labels to IDNA ASCII form."""

    def __call__(self, value):
        try:
            ascii_domain = idna.encode(
                str(value), uts46=True, std3_rules=True
            ).decode("ascii")
        except idna.IDNAError:
            raise ValidationError(self.message, code=self.code, params={"value": value})

        super().__call__(ascii_domain)


validate_inventory_domain_name = IDNADomainNameValidator(
    regex=DOMAIN_NAME_PATTERN,
    message=_(
        "Enter a valid domain name using letters, numbers, periods, and hyphens."
    ),
    code="invalid_domain_name",
)

validate_inventory_server_name = RegexValidator(
    regex=SERVER_NAME_PATTERN,
    message=_(
        "Enter a valid server name using letters, numbers, periods, underscores, and hyphens."
    ),
    code="invalid_server_name",
)
