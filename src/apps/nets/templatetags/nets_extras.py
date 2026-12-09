from django import template

register = template.Library()


@register.simple_tag
def next_scheduled_nets(limit=10):
    """[{"at", "s"}] for the next scheduled nets (the coming 60 days), soonest first."""
    from apps.nets import schedules

    return [{"at": at, "s": s} for at, s in schedules.upcoming(days=60, limit=limit)]
