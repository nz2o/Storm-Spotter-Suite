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


@shared_task(bind=True, max_retries=30)
def load_file(self, path, service, full, user_id=None, name=""):
    """An FCC file uploaded by hand (apps.uls.upload): loaded under the job lock, waiting
    for a running job to finish first. The file is deleted afterwards either way."""
    import os

    from django.contrib.auth import get_user_model

    by = get_user_model().objects.filter(pk=user_id).first() if user_id else None
    try:
        jobs.load_file(path, service, full, by=by, name=name)
    except jobs.Busy as exc:
        if self.request.retries < self.max_retries:
            raise self.retry(countdown=120) from exc
        logger.warning("ULS upload %s not loaded: a job held the lock for an hour", name)
    except (fcc.FccError, load.LoadError) as exc:
        logger.warning("ULS upload %s failed: %s", name, exc)
    try:
        os.unlink(path)
    except OSError:
        pass


@shared_task
def manual_lookup(raw_keys, provider, user_id=None):
    """Address problems → Look up ticked with… (owner request 2026-12-22)."""
    import uuid

    from django.contrib.auth import get_user_model

    by = get_user_model().objects.filter(pk=user_id).first() if user_id else None
    try:
        jobs.manual_lookup([uuid.UUID(k) for k in raw_keys], provider, by=by)
    except jobs.Busy:
        logger.info("ULS manual lookup not started: one is already running")


@shared_task
def apply_fixes(raw_keys):
    """Re-place the licenses whose fixes were just imported or pinned together (in the
    background: there can be thousands)."""
    import uuid

    from . import boundaries, geocode, problems

    keys = [uuid.UUID(k) for k in raw_keys]
    for start in range(0, len(keys), 5000):
        geocode.run(budget_seconds=1200, raw_keys=keys[start : start + 5000])
    boundaries.assign()  # the moved ones' counties and ZIP areas
    problems.forget_count()


@shared_task
def load_areas(user_id=None):
    """Config → FCC ULS Data → Load boundaries (counties and ZIP codes, about 80 MB)."""
    from django.contrib.auth import get_user_model

    from . import boundaries

    by = get_user_model().objects.filter(pk=user_id).first() if user_id else None
    try:
        jobs.load_areas(by=by)
    except jobs.Busy:
        logger.info("ULS boundaries not loaded: a job is already running")
    except boundaries.BoundaryError as exc:
        logger.warning("ULS boundaries failed: %s", exc)


@shared_task
def load_tiger(user_id=None, reload=False):
    """Config → FCC ULS Data → Local TIGER geocoder → Load (owner request 2026-12-18)."""
    from django.contrib.auth import get_user_model

    from . import tiger

    by = get_user_model().objects.filter(pk=user_id).first() if user_id else None
    try:
        jobs.load_tiger(by=by, reload=reload)
    except jobs.Busy:
        logger.info("TIGER data not loaded: a load is already running")
    except tiger.TigerError as exc:
        logger.warning("TIGER load failed: %s", exc)
