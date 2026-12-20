from celery import shared_task


@shared_task
def alert_dms():
    """Slack direct messages to members inside the alert types they chose (every 30 s)."""
    from . import mine

    return mine.alert_dms()
