from django import template

register = template.Library()


@register.simple_tag
def next_scheduled_net():
    """{"at", "s"} for the next scheduled net in the coming week, or None."""
    from apps.nets import schedules

    rows = schedules.upcoming(days=7, limit=1)
    return {"at": rows[0][0], "s": rows[0][1]} if rows else None
