"""Celery beat entry points for NWS ingest. Each run hands changes to the relay queue."""

import logging
from contextlib import contextmanager

import redis
from celery import shared_task
from django.conf import settings

from apps.core import status

from . import ingest, lsr, spc
from .nws import NWSClient, NWSNotConfigured, SpcClient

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
        for change in changes:
            relay_alert.delay(change.alert_id)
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
    """HWO / FTM / PNS for the selected offices: only the types ticked on the alerts stream."""
    from apps.slack.models import RelayStream
    from apps.slack.tasks import relay_text_product

    stream = RelayStream.objects.filter(code=RelayStream.Code.ALERTS).first()
    wanted = set(stream.product_types if stream else []) & set(lsr.TEXT_PRODUCT_TYPES)
    if not wanted:
        return 0
    with _single_run("ingest_text_products") as go:
        client = go and _client("text-products")
        if not client:
            return 0
        new_ids = lsr.ingest_text_products(client, wanted)
        for product_id in new_ids:
            relay_text_product.delay(product_id)
        return len(new_ids)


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


@shared_task
def ingest_spc_outlooks():
    from apps.slack.tasks import relay_spc_product

    with _single_run("ingest_spc_outlooks") as go:
        client, boundaries = _spc_setup("spc:outlooks") if go else (None, None)
        if not client:
            return 0
        new_ids = spc.ingest_outlooks(client, boundaries)
        for product_id in new_ids:
            relay_spc_product.delay(product_id)
        return len(new_ids)


@shared_task
def ingest_spc_mds():
    from apps.slack.tasks import relay_spc_product

    with _single_run("ingest_spc_mds") as go:
        client, boundaries = _spc_setup("spc:md") if go else (None, None)
        if not client:
            return 0
        try:
            new_ids = spc.ingest_mds(client, boundaries)
        except Exception as exc:
            status.set_feed("spc:md", False, str(exc)[:200])
            raise
        for product_id in new_ids:
            relay_spc_product.delay(product_id)
        return len(new_ids)
