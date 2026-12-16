"""Custom template tags for the reporting app."""

# Standard Libraries
import logging
from collections import defaultdict

# Django Imports
from django import template

# Ghostwriter Libraries
from ghostwriter.reporting.models import Evidence, Severity

register = template.Library()

# Using __name__ resolves to ghostwriter.reporting.template_tags.report_tags
logger = logging.getLogger(__name__)


@register.filter
def get_item(dictionary, key):
    """
    Return a key value from a dictionary object.

    **Parameters**

    ``dictionary``
        Python dictionary object to parse
    ``key``
        Key name to retrieve from the dictionary
    """
    # Use `get` to return `None` if not found
    return dictionary.get(key)


@register.simple_tag
def group_by_severity(queryset):
    """
    Group a queryset by the ``Severity`` field.

    **Parameters**

    ``queryset``
        Instance of :model:`reporting.Report` or :model:`reporting.Finding`
    """
    all_severity = Severity.objects.all().order_by("weight")
    severity_dict = defaultdict(list)
    for severity in all_severity:
        severity_dict[str(severity)] = {
            "tpl_name": f"severity_{severity.weight}",
            "findings": [],
            "weight": severity.weight,
        }
    for finding in queryset:
        severity_dict[str(finding.severity)]["findings"].append(finding)
    # Return a basic dict because templates can't handle defaultdict
    return dict(severity_dict)


@register.filter
def get_file_type(file):
    """
    Determine the file type of the given evidence file.

    **Parameters**

    ``file``
        Instance of :model:`reporting.Evidence`
    """
    if not isinstance(file, Evidence):
        return "unknown"
    try:
        path = file.get_document_path()
    except FileNotFoundError:
        return "missing"
    if not path.is_file():
        return "missing"
    if path.suffix.lower() in (".txt", ".log", ".md"):
        return "text"
    if path.suffix.lower() in (".jpg", ".png", ".jpeg"):
        return "image"
    return "unknown"


@register.filter
def get_file_content(file):
    """Return the contents of a text evidence file for preview."""
    if not isinstance(file, Evidence):
        return []
    try:
        path = file.get_document_path()
        if not path.is_file():
            return "FILE NOT FOUND"
        if path.suffix.lower() in (".txt", ".log", ".md"):
            return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "FILE NOT FOUND"
    except UnicodeError:
        return "UNABLE TO DECODE FILE"
    return []


@register.filter
def has_non_rt_fields(fields_spec):
    """
    Determine if the provided extra fields spec includes any non-RichText fields and return a boolean result.

    **Parameters**

    ``fields_spec``
        Extra fields spec list
    """
    non_rt_fields = False
    for spec in fields_spec:
        if spec.type != "rich_text":
            non_rt_fields = True

    return non_rt_fields


@register.filter
def truncate_filename(filename, length):
    """
    Truncate a filename to the specified length. The length is divided by 2 and the middle of the filename is replaced
    with ellipsis.

    **Parameters**

    ``filename``
        Filename to truncate
    ``length``
        Maximum length of the filename
    """
    if len(filename) > length:
        length = round((length - 3) / 2)
        return f"{filename[:length]}...{filename[-length:]}"
    return filename
