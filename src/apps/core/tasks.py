from celery import shared_task

from apps.core.partitions import ensure_monthly_partitions


@shared_task
def ensure_partitions():
    result = ensure_monthly_partitions()
    return {"created": result.created}
