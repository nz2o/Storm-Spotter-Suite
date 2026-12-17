"""ULS background jobs (FR-24 to FR-26): the hourly tick, and "Run now" from Config."""

import logging

from celery import shared_task

from . import fcc, jobs, load

logger = logging.getLogger(__name__)


@shared_task
def tick():
    jobs.tick()


@shared_task
def run_now(kind, user_id=None):
    from django.contrib.auth import get_user_model

    by = get_user_model().objects.filter(pk=user_id).first() if user_id else None
    try:
        jobs.run_now(kind, by=by)
    except jobs.Busy:
        logger.info("ULS %s not started: a job is already running", kind)
    except (fcc.FccError, load.LoadError) as exc:
        logger.warning("ULS %s failed: %s", kind, exc)
