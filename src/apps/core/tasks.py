from celery import shared_task

from apps.core.partitions import ensure_monthly_partitions
from apps.core.retention import run_retention


@shared_task
def ensure_partitions():
    return {"created": ensure_monthly_partitions().created}


@shared_task
def apply_retention():
    return {table: result.summary() for table, result in run_retention().items()}
