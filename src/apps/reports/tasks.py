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


@shared_task
def after_edit(report_id, edit_id):
    """After a sender edits their report (FR-66): look up a newly typed place, put it in the
    active net's queue if it now belongs there, note it in the net log, and update Slack."""
    from apps.slack.tasks import announce_report_edit

    from .geocode import geocode_report
    from .models import ReportEdit, SpotterReport

    report = SpotterReport.objects.filter(pk=report_id).first()
    edit = ReportEdit.objects.filter(pk=edit_id).first()
    if report is None or edit is None:
        return "gone"
    if report.geocode_status == "pending":
        try:
            geocode_report(report)
        except Exception:
            logger.exception("Geocoding edited report %s failed", report_id)
    _to_net(report)
    try:
        from apps.nets.service import note_report_edit

        note_report_edit(report, edit)
    except Exception:
        logger.exception("Noting the edit of report %s in the net log failed", report_id)
    announce_report_edit.delay(report_id, edit_id)
    return "ok"


@shared_task(ignore_result=True)
def fetch_photo_link(photo_id):
    """Store a copy of a photo link's image (Config → Photos: fetch copies)."""
    from . import photos

    status = photos.fetch_link(photo_id)
    if status == "copied":
        from .models import ReportPhoto

        report_id = ReportPhoto.objects.filter(pk=photo_id).values_list("report_id", flat=True)
        for pk in report_id:
            from apps.slack.tasks import refresh_spotter_post

            refresh_spotter_post.delay(pk)
    return status
