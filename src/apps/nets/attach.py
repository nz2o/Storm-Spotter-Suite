"""Fill a net's report queue by area and time (owner decision 2026-12-01): a storm report
joins the active net when it's sent while the net is active and its point lies inside the
net's CWAs. Reports without a point (a typed place the geocoders couldn't find) join too,
so nothing is missed; net control judges them from the text."""

from django.contrib.gis.db.models import Union
from django.db.models import Q

from apps.alerts.models import Office

from .models import Net


def area(net):
    return (
        Office.objects.filter(nets=net)
        .exclude(boundary__isnull=True)
        .aggregate(u=Union("boundary"))["u"]
    )


def in_area(net, report, shape=None):
    if report.location is None:
        return True
    shape = shape if shape is not None else area(net)
    return shape is not None and shape.intersects(report.location)


def auto_attach(report):
    """Called once a report's location is settled (after geocoding, if any)."""
    from .service import attach_report

    net = Net.objects.filter(status=Net.Status.ACTIVE).first()
    if net is None or report.created_at < net.activated_at:
        return None
    if report.moderation_status not in ("published", "approved"):
        return None
    if not in_area(net, report):
        return None
    return attach_report(net, report)


def attach_recent(net, since):
    """When a net is activated, bring in reports sent shortly before."""
    from apps.reports.models import SpotterReport

    from .service import attach_report

    shape = area(net)
    reports = SpotterReport.objects.filter(
        created_at__gte=since, moderation_status__in=("published", "approved")
    ).exclude(geocode_status="pending")
    if shape is not None:
        reports = reports.filter(Q(location__isnull=True) | Q(location__intersects=shape))
    for report in reports.order_by("created_at"):
        attach_report(net, report)
