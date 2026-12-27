"""Celery beat entry points for NWS ingest. Each run hands changes to the relay queue."""

import logging
from contextlib import contextmanager

import redis
from celery import shared_task
from django.conf import settings

from apps.core import status

from . import ingest, lsr, spc
from .models import TextProduct
from .nws import NWSClient, NWSNotConfigured, SpcClient, WeatherGovClient, WeatherGovFileClient

logger = logging.getLogger(__name__)


@contextmanager
def _single_run(name, timeout=300):
    """Skip a run if the previous one is still going (slow API, many zones to fetch)."""
    lock = redis.Redis.from_url(settings.REDIS_URL).lock(f"sss:lock:{name}", timeout=timeout)
    if not lock.acquire(blocking=False):
        logger.info("%s already running; skipping this run", name)
        yield False
        return
    try:
        yield True
    finally:
        try:
            lock.release()
        except redis.exceptions.LockError:
            pass


def _client(feed):
    try:
        return NWSClient()
    except NWSNotConfigured:
        status.set_feed(feed, False, "NWS_USER_AGENT not set — ingest paused")
        return None


@shared_task
def ingest_alerts():
    from apps.slack.tasks import relay_alert

    with _single_run("ingest_alerts") as go:
        client = go and _client("alerts")
        if not client:
            return 0
        try:
            changes = ingest.ingest_alerts(client)
        except Exception as exc:
            status.set_feed("alerts", False, str(exc)[:200])
            raise
        # One relay per alert: its segments (see ingest._sibling_state) are one post.
        for alert_id in dict.fromkeys(change.alert_id for change in changes):
            relay_alert.delay(alert_id)
        return len(changes)


@shared_task
def expire_alerts():
    from apps.slack.tasks import relay_alert

    changes = ingest.expire_alerts()
    for change in changes:
        relay_alert.delay(change.alert_id, expiring=True)
    # Closing posts that failed earlier (e.g. Slack rejected the edit) get another try.
    from apps.slack.relay import retry_failed_closings

    retry_failed_closings()
    return len(changes)


@shared_task
def ingest_lsr():
    from apps.slack.tasks import relay_storm_report

    from . import nwws_text

    if not nwws_text.poll_due("lsr"):
        return 0  # NWWS-OI is pushing LSRs; this poll is only the backstop
    with _single_run("ingest_lsr") as go:
        client = go and _client("lsr")
        if not client:
            return 0
        changes = lsr.ingest_lsr(client)
        for change in changes:
            relay_storm_report.delay(change.report_id, corrected=change.corrected)
        return len(changes)


@shared_task
def ingest_text_products():
    """HWO / FTM / PNS for the selected offices, their Graphical HWOs from weather.gov, and
    the National Water Center's AHDs. While NWWS-OI is connected it pushes all but the
    graphical HWOs (nwws_text), and their poll runs only hourly.

    HWOs, graphical HWOs and AHDs are always fetched: the map and home page show them
    (FR-121, FR-122).
    FTM / PNS only when ticked on the alerts stream; only ticked types are relayed to Slack.
    """
    from apps.slack.models import RelayStream
    from apps.slack.tasks import relay_text_product

    from . import outlooks

    stream = RelayStream.objects.filter(code=RelayStream.Code.ALERTS).first()
    to_slack = set(stream.product_types if stream else []) & set(lsr.TEXT_PRODUCT_TYPES)
    with _single_run("ingest_text_products") as go:
        client = go and _client("text-products")
        if not client:
            return 0
        from . import nwws_text

        new_ids, ahd_ids = [], []
        # NWWS-OI pushes these as they're issued; the poll is then only an hourly backstop.
        if nwws_text.poll_due("text"):
            new_ids = lsr.ingest_text_products(client, to_slack | {"HWO"})
            relay = TextProduct.objects.filter(id__in=new_ids, product_type__in=to_slack)
            for product_id in relay.values_list("id", flat=True):
                relay_text_product.delay(product_id)
            ahd_ids = outlooks.ingest_ahd(client)
        outlooks.ingest_ghwo(WeatherGovClient())  # weather.gov only: not on NWWS-OI
        return len(new_ids) + len(ahd_ids)


# Old beat entry name kept so a stale scheduler doesn't error during a rolling deploy.
ingest_hwo = ingest_text_products


def _spc_setup(feed):
    nws = _client(feed)
    if not nws:
        return None, None
    boundaries = spc.ensure_office_boundaries(nws)
    if not boundaries:
        status.set_feed(feed, False, "No selected CWA with a boundary yet")
        return None, None
    return SpcClient(), boundaries


def _spc_sources():
    """Config → Polling → SPC source: the order to try SPC and IEM in."""
    from . import spc_source
    from .nws import IemSpcClient

    sources = spc_source.order()
    return {"sources": sources, "iem": IemSpcClient() if "iem" in sources else None}


@shared_task
def ingest_spc_outlooks():
    from apps.slack.tasks import relay_spc_product

    with _single_run("ingest_spc_outlooks") as go:
        client, boundaries = _spc_setup("spc:outlooks") if go else (None, None)
        if not client:
            return 0
        new_ids = spc.ingest_outlooks(client, boundaries, **_spc_sources())
        for product_id in new_ids:
            relay_spc_product.delay(product_id)
        return len(new_ids)


@shared_task
def ingest_spc_mds():
    from apps.slack.tasks import relay_spc_product

    from . import spc_source

    if not spc_source.md_poll_due():
        return 0  # NWWS-OI is pushing MDs; this poll is only the backstop
    with _single_run("ingest_spc_mds") as go:
        client, boundaries = _spc_setup("spc:md") if go else (None, None)
        if not client:
            return 0
        try:
            new_ids = spc.ingest_mds(client, boundaries, **_spc_sources())
        except Exception as exc:
            status.set_feed("spc:md", False, str(exc)[:200])
            raise
        for product_id in new_ids:
            relay_spc_product.delay(product_id)
        return len(new_ids)


@shared_task
def ingest_surface_obs():
    """Surface observations in the selected CWAs for the map (FR-58)."""
    from . import conditions

    with _single_run("ingest_surface_obs") as go:
        if not go or not _client("surface_obs"):
            return 0
        return conditions.ingest_observations()


@shared_task
def ingest_river_gauges():
    """River gauges in the selected CWAs for the map (FR-59)."""
    from . import conditions

    with _single_run("ingest_river_gauges") as go:
        if not go or not _client("river_gauges"):
            return 0
        return conditions.ingest_gauges()


@shared_task
def ingest_nwr():
    """NOAA Weather Radio transmitters and county coverage for the map (FR-54)."""
    from . import nwr

    with _single_run("ingest_nwr") as go:
        if not go:
            return 0
        try:
            client = WeatherGovFileClient()
        except NWSNotConfigured:
            status.set_feed(nwr.FEED, False, "NWS_USER_AGENT not set — ingest paused")
            return 0
        return nwr.ingest(client)
