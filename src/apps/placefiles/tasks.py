from celery import shared_task

from apps.core import status

from . import service


@shared_task
def refresh_placefiles():
    """Polling feed "placefiles": fetch the URL placefiles that are due."""
    count = service.refresh_due()
    from .models import Placefile

    total = Placefile.objects.filter(kind="url", is_enabled=True).count()
    failing = Placefile.objects.filter(kind="url", is_enabled=True).exclude(fetch_error="")
    status.set_feed(
        "placefiles",
        not failing.filter(fetched_at__isnull=True).exists(),
        f"{total} live placefile(s); {count} fetched this check"
        + (f"; {failing.count()} with problems (Config → Placefiles)" if failing.exists() else ""),
    )
    return count


@shared_task
def fetch_placefile(placefile_id):
    from .models import Placefile

    placefile = Placefile.objects.filter(pk=placefile_id).first()
    return service.fetch(placefile) if placefile else None
