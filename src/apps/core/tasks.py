from celery import shared_task

from apps.core.partitions import ensure_monthly_partitions
from apps.core.retention import run_retention


@shared_task
def ensure_partitions():
    return {"created": ensure_monthly_partitions().created}


@shared_task
def apply_retention():
    return {table: result.summary() for table, result in run_retention().items()}


@shared_task
def dispatch_polls():
    """Start ingest feeds whose (admin-editable) poll interval has elapsed."""
    from apps.core.polling import dispatch

    return dispatch()


@shared_task
def load_zip_centroids():
    """Config → Reports → Load ZIP code centres (FR-86), and the hourly Census check."""
    from . import zipcodes

    try:
        return zipcodes.load()
    except zipcodes.ZipLoadError as exc:
        from .models import SiteSetting

        SiteSetting.objects.update_or_create(
            key=zipcodes.STATUS_KEY + ".error", defaults={"value": str(exc)}
        )
        return 0


@shared_task
def census_check():
    """The Census job (owner request 2026-12-17: kept apart from the FCC ULS jobs): load the
    ZIP code centres if they're missing. They're the fallback location for reports, people
    and licenses alike; a 1 MB Census file. Status and errors show in Config → Reports."""
    from .models import ZipCentroid

    if ZipCentroid.objects.exists():
        return 0
    return load_zip_centroids()
