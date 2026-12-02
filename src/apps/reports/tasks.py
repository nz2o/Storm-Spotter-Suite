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
    _to_net(report)
    relay_spotter_report.delay(report_id)
    return status


def _to_net(report):
    """Put the report in the active net's queue when it belongs there (by area and time)."""
    from apps.nets.attach import auto_attach

    try:
        auto_attach(report)
    except Exception:
        logger.exception("Adding report %s to the active net failed", report.pk)


def after_submit(report):
    """What to queue once a new report is committed."""
    if report.geocode_status == "pending":
        geocode_then_relay.delay(report.pk)
    else:
        from apps.slack.tasks import relay_spotter_report

        _to_net(report)
        relay_spotter_report.delay(report.pk)
