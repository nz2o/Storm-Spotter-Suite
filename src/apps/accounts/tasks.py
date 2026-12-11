from celery import shared_task


@shared_task
def lift_expired_suspensions():
    """Restore accounts whose suspension has run out (moderators' are 48 hours at most)."""
    from .suspension import lift_expired

    return lift_expired()


@shared_task
def purge_location_history():
    """Delete live-tracking history older than each person's limit (FR-85)."""
    from .presence import purge

    return purge()
