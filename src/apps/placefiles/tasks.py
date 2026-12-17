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


@shared_task
def notify_list_request(list_id):
    """Tell the administrators' Slack channel (Config → Polling → Placefiles) that someone
    asked for a place list to be made public (FR-181). Names only: the places stay private
    until approved."""
    from django.conf import settings

    from apps.aprs.messages import _bot, _esc, _send

    from . import config
    from .models import PlaceList

    channel = config.get()["list_review_channel"]
    lst = PlaceList.objects.filter(pk=list_id, status="requested").select_related("owner").first()
    if not channel or lst is None:
        return False
    bot = _bot()
    if bot is None:
        return False
    who = lst.owner.get_full_name() or lst.owner.get_username()
    where = (
        f" <{settings.ADMIN_BASE_URL}/config/place-lists/|Review it>"
        if settings.ADMIN_BASE_URL
        else " Review it in Config → Map → Place lists."
    )
    count = lst.items.count()
    text = (
        f"🗺️ {_esc(who)} asked for the place list “{_esc(lst.name)}” ({count} places) to be "
        f"made public.{where}"
    )
    _send(bot, channel, text)
    return True
