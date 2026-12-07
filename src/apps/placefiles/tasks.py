from celery import shared_task

from apps.core import status

from . import service


@shared_task
def refresh_placefiles():
    """Polling feed "placefiles": fetch the URL placefiles that are due."""
    count = service.refresh_due()
    from . import demand
    from .models import Placefile

    live = list(Placefile.objects.filter(kind="url", is_enabled=True).values_list("pk", "on_slack"))
    in_use = sum(1 for pk, on_slack in live if on_slack or demand.wanted(pk))
    failing = Placefile.objects.filter(kind="url", is_enabled=True).exclude(fetch_error="")
    status.set_feed(
        "placefiles",
        not failing.filter(fetched_at__isnull=True).exists(),
        f"{len(live)} live placefile(s), {in_use} in use (the rest idle, not polled); "
        f"{count} fetched this check"
        + (
            f"; {failing.count()} with problems (Config → Polling → Placefiles)"
            if failing.exists()
            else ""
        ),
    )
    return count


@shared_task
def fetch_placefile(placefile_id):
    from .models import Placefile

    placefile = Placefile.objects.filter(pk=placefile_id).first()
    return service.fetch(placefile) if placefile else None
