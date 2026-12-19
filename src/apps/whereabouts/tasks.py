from celery import shared_task


@shared_task
def tornado_dms():
    """Slack direct messages to members inside a Tornado Warning (every 30 s)."""
    from . import inside

    return inside.tornado_dms()
