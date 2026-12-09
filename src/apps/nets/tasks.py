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
