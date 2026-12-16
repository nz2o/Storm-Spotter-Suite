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
