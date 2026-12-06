"""{{ value|local:"H:i" }}: a time in the viewer's zone, marked with it.

In UTC (no zone on the profile) it reads "14:05Z"; otherwise "09:05 CDT". The format is
Django's date format; the zone mark is added after it.
"""

from datetime import datetime

from django import template
from django.template.defaultfilters import date as date_filter
from django.utils import timezone

register = template.Library()


def zone_mark(value=None):
    """'Z' in UTC, else the zone's short name at that moment (CST/CDT)."""
    zone = timezone.get_current_timezone()
    if getattr(zone, "key", str(zone)) in ("UTC", "Etc/UTC"):
        return "Z"
    if value is None:
        moment = timezone.localtime()
    elif isinstance(value, datetime) and timezone.is_aware(value):
        moment = timezone.localtime(value)
    else:  # a plain date: the zone's name today
        moment = timezone.localtime()
    return " " + moment.strftime("%Z")


@register.filter(expects_localtime=True)
def local(value, fmt="H:i"):
    if value in (None, ""):
        return ""
    return f"{date_filter(value, fmt)}{zone_mark(value)}"


@register.simple_tag
def zone_name():
    """The IANA name of the zone times are shown in ('' for UTC), for scripts."""
    key = getattr(timezone.get_current_timezone(), "key", "")
    return "" if key in ("UTC", "Etc/UTC") else key


@register.filter
def person(user, fallback="—"):
    """A user's full name, else their username; ``fallback`` when there is no user (an
    automatic decision, or a removed account). Safe on empty ForeignKeys, unlike
    ``x.by.get_full_name|default:x.by.username``, which raises when ``x.by`` is None."""
    if user is None or user == "":
        return fallback
    return user.get_full_name() or user.username
