"""Slack posts about nets (owner requests 2026-12-10): the scheduled-net reminder, with a
link to join, and notices to the channel an administrator picks (Config → Nets) when a net
opens (someone opens it, or takes NCS of one waiting for an NCS), is secured or cancelled,
and when a scheduled net is cancelled ahead (or put back on)."""

import logging
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.urls import reverse

logger = logging.getLogger(__name__)
NET_EVENTS = ("opened", "secured", "cancelled")
SCHEDULE_EVENTS = ("cancelled", "restored")


def join_url(schedule=None):
    """The link people follow to join: the net's page once it's open, else the Nets page."""
    url = settings.PUBLIC_BASE_URL + reverse("net-join")
    return f"{url}?schedule={schedule.pk}" if schedule is not None else url


def post(stream, text):
    """Post plain text to a relay stream's channel. Raises on failure."""
    from apps.slack import relay
    from apps.slack.models import DeliveryMethod

    method, transport = relay._transport(stream, relay._config())
    if method == DeliveryMethod.BOT:
        transport.post(transport.channel, text, None)
    else:
        transport.post(text, None)


def notice_stream():
    """The stream net notices go to, or None (off)."""
    from apps.slack.models import RelayStream

    from . import config

    code = config.get()["notice_stream"]
    return RelayStream.objects.filter(code=code).first() if code else None


def _title(name, net_type, service):
    return f"*{name}* ({net_type}, {service})"


def net_text(net, event):
    title = _title(net.name, net.net_type, net.get_service_display())
    url = settings.PUBLIC_BASE_URL + reverse("net", args=[net.pk])
    org = f" · {net.organization}" if net.organization_id else ""
    if event == "opened":
        shift = net.current_shift()
        how = "is on standby" if net.is_standby else "is active"
        where = f" · {net.frequency_label()}" if net.frequency_mhz else ""
        under = f" · under {net.opened_under.event_type}" if net.opened_under_id else ""
        ncs = f" · NCS {shift.callsign}" if shift and shift.callsign else ""
        checkin = settings.PUBLIC_BASE_URL + reverse("net-check-in", args=[net.pk])
        return (
            f":radio: {title} {how}{org}{where}{ncs}{under}\n<{url}|Join the net>"
            f" · <{checkin}|Check in online>"
        )
    if event == "secured":
        stations = net.stations.count()
        count = f"{stations} station{'s' if stations != 1 else ''}"
        return f":white_check_mark: {title} secured{org} · {count} checked in · <{url}|Net log>"
    last = net.log.filter(kind="cancelled").first()
    why = ""
    if last is not None and last.text.startswith("Net cancelled"):
        why = last.text[len("Net cancelled") :].lstrip(".: ")
    return f":x: {title} cancelled{org}" + (f": {why}" if why else "") + f" · <{url}|Net log>"


def schedule_text(schedule, at, event):
    from .schedules import _zone

    local = at.astimezone(_zone(schedule))
    title = _title(schedule.name, schedule.net_type, schedule.get_service_display())
    when = f"{local:%a %b %-d %H:%M %Z}"
    if event == "cancelled":
        return f":x: {title} on {when} is cancelled."
    return f":radio: {title} on {when} is back on.\n<{join_url(schedule)}|Join the net>"


def _send(text, what):
    stream = notice_stream()
    if stream is None:
        return False
    try:
        post(stream, text)
    except Exception as exc:  # noqa: BLE001  a failed notice mustn't fail anything else
        logger.warning("Net notice (%s) failed: %s", what, exc)
        return False
    return True


def send_net(net_id, event):
    """Post a net notice. True when posted; False when off, gone or failed."""
    from .models import Net

    net = (
        Net.objects.filter(pk=net_id)
        .select_related("net_type", "organization", "opened_under__event_type")
        .first()
    )
    if net is None or event not in NET_EVENTS:
        return False
    return _send(net_text(net, event), f"net {net_id} {event}")


def send_schedule(schedule_id, at_iso, event):
    from .models import NetSchedule

    schedule = NetSchedule.objects.filter(pk=schedule_id).select_related("net_type").first()
    if schedule is None or event not in SCHEDULE_EVENTS:
        return False
    at = datetime.fromisoformat(at_iso)
    return _send(schedule_text(schedule, at, event), f"schedule {schedule_id} {event}")


def queue(net, event):
    """After the transaction commits, post the notice (when an administrator turned it on)."""
    from .tasks import notify_net

    if notice_stream() is not None:
        transaction.on_commit(lambda: notify_net.delay(net.pk, event))


def queue_schedule(schedule, at, event):
    from .tasks import notify_schedule

    if notice_stream() is not None:
        transaction.on_commit(lambda: notify_schedule.delay(schedule.pk, at.isoformat(), event))
