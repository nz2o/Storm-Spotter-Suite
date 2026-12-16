from celery import shared_task


@shared_task
def sync_monitor():
    """Push Config → APRS to the APRS monitor and read its status (FR-169)."""
    from . import sync

    return bool(sync.sync().get("applied_version"))


@shared_task
def follow_positions():
    """APRS as live location (FR-174): record followed people's newest APRS positions."""
    from . import live

    return live.poll()


@shared_task
def poll_messages():
    """APRS messages and bulletins (FR-175 to FR-177), and Mic-E emergencies on Slack."""
    from . import messages

    return messages.poll()


@shared_task
def purge_messages():
    """Messages past Config → APRS → Message retention."""
    from . import messages

    return messages.purge()
