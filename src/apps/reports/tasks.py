"""Background work after a report is saved: geocode a typed location, then relay to Slack
(so the Slack post carries a map whenever the place was found)."""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def geocode_then_relay(report_id):
    from apps.slack.tasks import relay_spotter_report

    from .geocode import geocode_report
    from .models import SpotterReport

    report = SpotterReport.objects.filter(pk=report_id).first()
    if report is None:
        return "gone"
    try:
        status = geocode_report(report)
    except Exception:
        # Never lose the Slack post over a geocoder problem.
        logger.exception("Geocoding report %s failed", report_id)
        status = "error"
    relay_spotter_report.delay(report_id)
    return status


def after_submit(report):
    """What to queue once a new report is committed."""
    if report.geocode_status == "pending":
        geocode_then_relay.delay(report.pk)
    else:
        from apps.slack.tasks import relay_spotter_report

        relay_spotter_report.delay(report.pk)
