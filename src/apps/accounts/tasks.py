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


@shared_task
def refresh_signin_photo(user_id, provider, force=False):
    """Copy a person's Slack or Google sign-in photo (FR-180)."""
    from .avatars import refresh_signin

    return refresh_signin(user_id, provider, force=force)


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def distress_slack(call_id, event, text=""):
    """A distress call's Slack message (FR-165)."""
    from .distress import post

    return post(call_id, event, text)
