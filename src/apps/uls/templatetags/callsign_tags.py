"""{{ callsign|cs_check }}: the FCC license mark after a callsign (✅ ❌ ‼️, apps.uls.verify).
Built in to every template (settings TEMPLATES builtins)."""

from django import template

register = template.Library()


@register.filter
def cs_check(callsign):
    from apps.uls.verify import badge

    return badge(callsign)
