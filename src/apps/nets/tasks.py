import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def locate_station(station_id):
    """Put a checked-in station on the net map from the place NCS typed (approximate)."""
    from django.contrib.gis.geos import Point

    from apps.reports import geocode

    from .models import Station

    station = Station.objects.filter(pk=station_id, location__isnull=True).first()
    if station is None or not station.location_text:
        return "skip"
    try:
        found = geocode.lookup([station.location_text])
    except Exception:
        logger.exception("Locating station %s failed", station_id)
        return "error"
    if not found:
        return "not_found"
    lat, lon, _provider = found
    Station.objects.filter(pk=station_id, location__isnull=True).update(
        location=Point(lon, lat, srid=4326), location_source="geocoded"
    )
    return "found"


@shared_task
def locate_note(entry_id):
    """Put a log note on the net map from the place net control typed (approximate)."""
    from django.contrib.gis.geos import Point

    from apps.reports import geocode

    from .models import LogEntry

    entry = LogEntry.objects.filter(pk=entry_id, location__isnull=True).first()
    if entry is None or not entry.location_text:
        return "skip"
    try:
        found = geocode.lookup([entry.location_text])
    except Exception:
        logger.exception("Locating log note %s failed", entry_id)
        return "error"
    if not found:
        return "not_found"
    lat, lon, _provider = found
    LogEntry.objects.filter(pk=entry_id, location__isnull=True).update(
        location=Point(lon, lat, srid=4326)
    )
    return "found"


@shared_task
def attach_report(report_id):
    from apps.reports.models import SpotterReport

    from .attach import auto_attach

    report = SpotterReport.objects.filter(pk=report_id).first()
    if report is not None:
        auto_attach(report)


@shared_task
def run_schedules():
    """Every minute: open scheduled nets due on standby, send due reminders."""
    from . import schedules

    return len(schedules.run())


@shared_task
def notify_net(net_id, event):
    """Post a net notice (opened, secured, cancelled) to the channel an administrator chose."""
    from . import notify

    return notify.send_net(net_id, event)


@shared_task
def notify_schedule(schedule_id, at_iso, event):
    """Post that a scheduled net was cancelled ahead, or put back on."""
    from . import notify

    return notify.send_schedule(schedule_id, at_iso, event)


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def district_shape(district_id):
    """A district's outline after its counties changed (FR-76)."""
    from .districts import refresh_shape

    refresh_shape(district_id)
    return district_id


@shared_task
def update_repeater_use():
    """Repeaters' last used (FR-62) from APRS beacons since the last run."""
    from . import lastused

    return lastused.update()
