"""Every change to a net goes through here: one function per action, each in a
transaction, each writing its net log line (FR-53). Because every change writes a log
line, the newest log id is also the net's "version" the polling screen compares."""

import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib.gis.geos import Point
from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from apps.accounts import callsigns
from apps.accounts.models import User
from apps.core.models import Place

from . import gmrs
from .models import (
    KIND_KEYS,
    STATION_KINDS,
    ChecklistTemplate,
    LogEntry,
    NcsShift,
    Net,
    NetReport,
    NetType,
    Repeater,
    Station,
    Task,
)

CALLSIGN = re.compile(r"^[A-Z0-9/]{3,10}$")
ATTACH_RECENT = timedelta(minutes=30)
K = LogEntry.Kind


class NetError(Exception):
    """A request that can't be done; the message is shown to the person."""


def _log(net, kind, text="", callsign="", report=None, by=None, at=None):
    return LogEntry.objects.create(
        net=net,
        at=at or timezone.now(),
        kind=kind,
        station_callsign=callsign,
        text=text,
        report=report,
        created_by=by,
    )


def version(net):
    """Changes whenever anything on the net changes (see module docstring)."""
    return LogEntry.objects.filter(net=net).aggregate(v=Max("id"))["v"] or 0


def clean_callsign(value):
    call = (value or "").strip().upper()
    if not CALLSIGN.match(call):
        raise NetError("Enter a callsign: 3–10 letters and numbers (e.g. KD4ABC).")
    return call


def _locked(net):
    """Re-read the net with a row lock, so concurrent actions see each other."""
    return Net.objects.select_for_update().get(pk=net.pk)


def _require_active(net):
    if not net.is_open:
        raise NetError(
            "This net was cancelled." if net.is_cancelled else "This net has been secured."
        )


def checklist_for(organization):
    if organization is not None:
        own = ChecklistTemplate.objects.filter(organization=organization).first()
        if own is not None:
            return own
    return ChecklistTemplate.objects.filter(organization__isnull=True).first()


def operating_as(net, user):
    """What this person goes by on this net: what they operated as when they were NCS on it,
    else their own callsign for the net's service (or name, on a chat net)."""
    shift = net.shifts.filter(user=user).order_by("-started_at").first() if user.pk else None
    if shift is not None:
        return shift.callsign
    if net.service == Net.Service.CHAT:
        return callsigns.chat_name(user)
    if net.service == Net.Service.GMRS:
        return (user.gmrs_callsign or "").upper()
    return (user.callsign or "").upper()


def _operator(user, service, chosen):
    try:
        return callsigns.check(user, service, chosen)
    except ValueError as exc:
        raise NetError(str(exc)) from None


def activate(
    user, name, offices, repeaters=(), organization=None, notes="", opened_under=None,
    service="amateur", net_type=None, acting_as="", standby=False, schedule=None,
):  # fmt: skip
    """Open a net with `user` as NCS, operating as `acting_as` (their own callsign if not
    given; owner decision 2026-12-08). Only one net can be active: if someone else got there
    first, NetError says who."""
    now = timezone.now()
    name = (name or "").strip()
    if not name:
        raise NetError("Give the net a name.")
    if service not in Net.Service.values:
        raise NetError("Choose amateur radio, GMRS or chat.")
    if net_type is None:  # callers that don't ask: a weather net, as before
        net_type = NetType.objects.filter(code="weather").first()
    if net_type is None:
        raise NetError("Choose the type of net.")
    if not offices:
        raise NetError("Choose at least one CWA for the net's area.")
    call = _operator(user, service, acting_as)
    try:
        with transaction.atomic():
            net = Net.objects.create(
                name=name[:150],
                status=Net.Status.STANDBY if standby else Net.Status.ACTIVE,
                schedule=schedule,
                service=service,
                net_type=net_type,
                organization=organization,
                activated_at=now,
                activated_by=user,
                opened_under=opened_under,
                notes=notes,
                created_by=user,
                modified_by=user,
            )
    except IntegrityError:
        current = Net.objects.filter(status__in=Net.OPEN, organization=organization).first()
        shift = current.current_shift() if current else None
        who = f" by NCS {shift.callsign}" if shift else ""
        whose = f"{organization}'s net" if organization else "A net with no organization"
        raise NetError(f"{whose} is already open{who}.") from None
    with transaction.atomic():
        net.offices.set(offices)
        net.repeaters.set(repeaters)
        NcsShift.objects.create(net=net, user=user, callsign=call, how="activated", started_at=now)
        template = checklist_for(organization)
        if template is not None:
            Task.objects.bulk_create(
                Task(net=net, label=item.label, sort=item.sort) for item in template.items.all()
            )
        text = f"{net.net_type} net {'opened on standby' if standby else 'activated'} on "
        text += f"{net.get_service_display()}. NCS {call}"
        own = (user.callsign or "").upper()
        if service == Net.Service.AMATEUR and call != own:
            text += f" (operated by {own or callsigns.chat_name(user)})"
        text += "."
        if opened_under is not None:
            text += f" Opened under {opened_under.event_type.name}"
            if opened_under.warning_id:
                text += f" {opened_under.warning_id}"
            text += "."
        _log(net, K.ACTIVATED, text, call, by=user, at=now)
        # The first repeater chosen is where the net starts; net control can change it.
        first = next(iter(sorted(repeaters, key=lambda r: (r.callsign, r.frequency_mhz))), None)
        if first is not None:
            net.frequency_mhz, net.frequency_repeater = first.frequency_mhz, first
            if service == Net.Service.GMRS:
                net.channel = gmrs.for_frequency(first.frequency_mhz, repeater=True) or ""
                if not net.channel:  # not a GMRS repeater: no channel to put the net on
                    net.frequency_mhz = net.frequency_repeater = None
            if service == Net.Service.CHAT:
                net.frequency_mhz = net.frequency_repeater = None
        if net.frequency_mhz is not None:
            net.save(update_fields=["frequency_mhz", "frequency_repeater", "channel"])
            _log(net, K.FREQUENCY, f"Net on {net.frequency_label}", call, by=user, at=now)
    from .attach import attach_recent

    attach_recent(net, since=now - ATTACH_RECENT)
    return net


def take_over(net, user, acting_as=""):
    """Take over NCS; on a net waiting for an NCS, take NCS, which makes it active."""
    call = _operator(user, net.service, acting_as)
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        now = timezone.now()
        if net.is_waiting:
            NcsShift.objects.create(
                net=net, user=user, callsign=call, how="claimed", started_at=now
            )
            net.status, net.modified_by = Net.Status.ACTIVE, user
            net.save(update_fields=["status", "modified_by", "modified_at"])
            return _log(net, K.NCS_CHANGE, f"{call} took NCS. Net active.", call, by=user)
        current = net.current_shift()
        if current and current.user_id == user.pk:
            raise NetError("You're already NCS.")
        if current:
            current.ended_at = now
            current.save(update_fields=["ended_at"])
        NcsShift.objects.create(net=net, user=user, callsign=call, how="took_over", started_at=now)
        was = f" from {current.callsign}" if current else ""
        return _log(net, K.NCS_CHANGE, f"{call} took over as NCS{was}.", call, by=user)


def set_standby(net, by, standby):
    """Net control puts the net on standby, or makes it active again (owner request
    2026-12-08). Logged; a resumed net's station ID countdown starts again."""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        if net.is_waiting:
            raise NetError("No one is NCS yet: take NCS first.")
        want = Net.Status.STANDBY if standby else Net.Status.ACTIVE
        if net.status == want:
            raise NetError("The net is already on standby." if standby else "The net is active.")
        net.status, net.modified_by = want, by
        net.save(update_fields=["status", "modified_by", "modified_at"])
        shift = net.current_shift()
        call = (shift.callsign if shift else "") or operating_as(net, by)
        if standby:
            return _log(net, K.STANDBY, "", call, by=by)
        return _log(net, K.RESUMED, "", call, by=by)


def open_waiting(schedule):
    """A scheduled net that came due opens with no NCS (owner request 2026-12-08)."""
    now = timezone.now()
    try:
        with transaction.atomic():
            net = Net.objects.create(
                name=schedule.name[:150], status=Net.Status.WAITING, service=schedule.service,
                net_type=schedule.net_type, organization=schedule.organization,
                activated_at=now, notes=schedule.notes, schedule=schedule,
            )  # fmt: skip
    except IntegrityError:
        raise NetError("Another net of the same organization was open at the start time.") from None
    with transaction.atomic():
        from apps.alerts.models import Office

        offices = list(schedule.offices.all()) or list(Office.objects.filter(is_selected=True))
        net.offices.set(offices)
        repeaters = list(schedule.repeaters.all())
        net.repeaters.set(repeaters)
        template = checklist_for(schedule.organization)
        if template is not None:
            Task.objects.bulk_create(
                Task(net=net, label=item.label, sort=item.sort) for item in template.items.all()
            )
        _log(net, K.ACTIVATED, f"Scheduled {net.net_type} net opened on "
             f"{net.get_service_display()}, waiting for an NCS.", at=now)  # fmt: skip
    from .attach import attach_recent

    attach_recent(net, since=now - ATTACH_RECENT)
    return net


def secure_unclaimed(net):
    """No one took NCS by the end of the scheduled time: cancel it."""
    with transaction.atomic():
        net = _locked(net)
        if not net.is_waiting:
            return None
        now = timezone.now()
        count = net.stations.filter(checked_out_at__isnull=True).update(checked_out_at=now)
        net.status, net.secured_at = Net.Status.CANCELLED, now
        net.save(update_fields=["status", "secured_at", "modified_at"])
        text = "Net cancelled: no one took NCS by the scheduled end."
        if count:
            text += f" {count} station{'s' if count != 1 else ''} checked out."
        return _log(net, K.CANCELLED, text, at=now)


def can_cancel(net):
    """A net can be cancelled instead of run while it's open and no one has checked in."""
    return net.is_open and not net.stations.exists()


def cancel(net, user, reason=""):
    """Close the net without running it (owner request 2026-12-10): it's waiting for an NCS,
    or no one checked in."""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        if not can_cancel(net):
            raise NetError("Stations have checked in: secure the net instead.")
        now = timezone.now()
        net.shifts.filter(ended_at__isnull=True).update(ended_at=now)
        net.status, net.secured_at = Net.Status.CANCELLED, now
        net.secured_by = net.modified_by = user
        net.save(update_fields=["status", "secured_at", "secured_by", "modified_by", "modified_at"])
        reason = (reason or "").strip()[:200]
        text = "Net cancelled." + (f" {reason}" if reason else "")
        return _log(net, K.CANCELLED, text, operating_as(net, user), by=user, at=now)


def secure(net, user):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        now = timezone.now()
        net.shifts.filter(ended_at__isnull=True).update(ended_at=now)
        still_in = net.stations.filter(checked_out_at__isnull=True)
        count = still_in.update(checked_out_at=now)
        net.status = Net.Status.SECURED
        net.secured_at = now
        net.secured_by = user
        net.modified_by = user
        net.save(update_fields=["status", "secured_at", "secured_by", "modified_by", "modified_at"])
        text = "Net secured."
        if count:
            text += f" {count} station{'s' if count != 1 else ''} checked out."
        return _log(net, K.SECURED, text, operating_as(net, user), by=user, at=now)


def _kind(kind):
    if kind not in STATION_KINDS:
        raise NetError("Choose Mobile, Mobile + APRS, Mobile + SpotterNetwork, Fixed or Standby.")
    return STATION_KINDS[kind]


def _point(lat, lon):
    """A pinned spot from the map, or None. Bad numbers are an error, not ignored."""
    if lat in (None, "") and lon in (None, ""):
        return None
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        raise NetError("The pinned spot didn't come through; pin it again.") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise NetError("The pinned spot is off the map; pin it again.")
    return Point(lon, lat, srid=4326)


def _previous_location(call):
    """Where this callsign was last checked in as a fixed station with a known spot."""
    return (
        Station.objects.filter(callsign=call, status="fixed", location__isnull=False)
        .order_by("-checked_in_at")
        .first()
    )


def check_in(net, by, callsign, kind="fixed", location_text="", name="", lat=None, lon=None):
    """Check a station in; checking in a station that's already in updates it.

    Where it is: a spot pinned on the map; else the place typed (from core_place if it's
    been looked up before, otherwise looked up in the background); else, for a fixed
    station, where that callsign last checked in from."""
    from apps.core import places

    chat = net.service == Net.Service.CHAT
    if chat:  # a chat net: the station is the person's name (owner decision 2026-12-08)
        call, who = "", " ".join((callsign or "").split())[:150]
        if not who:
            raise NetError("Enter a name.")
    else:
        call = who = clean_callsign(callsign)
    status, telemetry, label = _kind(kind)[:3]
    location_text = (location_text or "").strip()[:200]
    pinned = _point(lat, lon)
    where, source = None, ""
    if pinned is not None:
        where, source = pinned, Station.LocationSource.PINNED
        if location_text:
            places.remember(location_text, pinned.y, pinned.x, source=Place.Source.PINNED)
    elif location_text:
        known = places.find(location_text)
        if known:
            where, source = Point(known[1], known[0], srid=4326), Station.LocationSource.GEOCODED
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        open_ = net.stations.filter(checked_out_at__isnull=True)
        station = (
            open_.filter(callsign="", name__iexact=who) if chat else open_.filter(callsign=call)
        ).first()
        if station is None and not chat:
            # Heard on the air after checking in online: the same check-in, now by callsign.
            person = _person(net.service, who)
            online = person and open_.filter(user=person, callsign="", online=True).first()
            if online:
                online.callsign, online.online = call, False
                online.save(update_fields=["callsign", "online"])
                station = online
        if where is None and not location_text and status == "fixed" and not chat:
            last = _previous_location(call)
            if last is not None and (station is None or station.location is None):
                where, source = last.location, Station.LocationSource.PREVIOUS
                location_text = last.location_text
        text = _station_text(label, location_text)
        if source == Station.LocationSource.PINNED:
            text += " (pinned)"
        elif source == Station.LocationSource.PREVIOUS:
            text += " (last known location)" if location_text else " · last known location"
        if station is not None:
            station.status, station.telemetry = status, telemetry
            fields = ["status", "telemetry"]
            if where is not None or (location_text and location_text != station.location_text):
                station.location_text = location_text or station.location_text
                station.location, station.location_source = where, source
                fields += ["location_text", "location", "location_source"]
            station.save(update_fields=fields)
            entry = _log(net, K.STATUS, text, who, by=by)
        else:
            person = _person(net.service, who)
            station = Station.objects.create(
                net=net,
                callsign=call,
                user=person,
                name=who
                if chat
                else ((name or "").strip()[:150] or (person.get_full_name() if person else "")),
                status=status,
                telemetry=telemetry,
                location_text=location_text,
                location=where,
                location_source=source,
                checked_in_at=timezone.now(),
                created_by=by,
            )
            entry = _log(net, K.CHECK_IN, text, who, by=by)
        if source == Station.LocationSource.PINNED:
            _trail_pin(station, where)
        if not chat:  # heard on the air: the net's repeaters were just used (FR-62)
            from . import lastused

            lastused.record(net.repeaters.all(), entry.at, "net", call)
    if location_text and station.location is None:
        from .tasks import locate_station

        transaction.on_commit(lambda: locate_station.delay(station.pk))
    return entry


def _person(service, who):
    """The account behind a check-in: by amateur or GMRS callsign, or on a chat net by full
    name or username when exactly one account matches."""
    people = User.objects.filter(is_active=True)
    if service == Net.Service.GMRS:
        return people.filter(gmrs_callsign__iexact=who).first()
    if service == Net.Service.CHAT:
        first, _, last = who.partition(" ")
        found = list(
            people.filter(
                Q(username__iexact=who) | Q(first_name__iexact=first, last_name__iexact=last)
            )[:2]
        )
        return found[0] if len(found) == 1 else None
    return people.filter(callsign__iexact=who).first()


def parse_check_ins(text, kind, location_text="", chat=False):
    """What net control typed in the callsign box, as [(callsign, kind, location)].

    Several stations at once, separated by commas or semicolons; each may be followed by a
    type key and a place: "KD4ABC, N4XYZ ma, W4QRS f Pelham city hall". Without a key the
    type chosen in the form applies; the form's place field applies when there's one."""
    entries = [e.strip() for e in re.split(r"[,;\n]+", text or "") if e.strip()]
    if not entries:
        raise NetError("Enter a callsign (or a name, on a chat net).")
    if chat:  # names: no type keys or places after them
        place = location_text if len(entries) == 1 else ""
        return [(entry, kind, place) for entry in entries]
    out = []
    for entry in entries:
        words = entry.split()
        call, rest = words[0], words[1:]
        this_kind = kind
        if rest and rest[0].lower() in KIND_KEYS:
            this_kind = KIND_KEYS[rest[0].lower()]
            rest = rest[1:]
        place = " ".join(rest) or (location_text if len(entries) == 1 else "")
        out.append((call, this_kind, place))
    return out


def check_in_many(net, by, text, kind="fixed", location_text="", lat=None, lon=None):
    """Check in everyone typed; the good ones go in even if one callsign is wrong."""
    rows = parse_check_ins(text, kind, location_text, chat=net.service == Net.Service.CHAT)
    done, bad = [], []
    for call, this_kind, place in rows:
        pin = (lat, lon) if len(rows) == 1 else (None, None)
        try:
            check_in(net, by, call, this_kind, place, lat=pin[0], lon=pin[1])
            done.append(call if net.service == Net.Service.CHAT else call.upper())
        except NetError as exc:
            if len(rows) == 1:
                raise
            bad.append(f"{call} ({exc})")
    if bad:
        raise NetError(
            (f"Checked in {', '.join(done)}. " if done else "")
            + "Not checked in: "
            + "; ".join(bad)
        )
    return done


def _station_text(label, location_text):
    return label + (f" · {location_text}" if location_text else "")


def _open_station(net, station_id):
    station = net.stations.filter(pk=station_id, checked_out_at__isnull=True).first()
    if station is None:
        raise NetError("That station isn't checked in.")
    return station


def check_out(net, by, station_id):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = _open_station(net, station_id)
        station.checked_out_at = timezone.now()
        station.save(update_fields=["checked_out_at"])
        return _log(net, K.CHECK_OUT, "", station.label, by=by, at=station.checked_out_at)


def set_status(net, by, station_id, kind):
    status, telemetry, label = _kind(kind)[:3]
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = _open_station(net, station_id)
        if (station.status, station.telemetry) == (status, telemetry):
            return None
        station.status, station.telemetry = status, telemetry
        station.save(update_fields=["status", "telemetry"])
        return _log(net, K.STATUS, label, station.label, by=by)


def _trail_pin(station, point):
    """Net control pinned a person's station: it goes on their trail (owner request
    2026-12-10), with their station status."""
    if station.user_id is None or point is None:
        return
    from apps.accounts.models import LocationFix

    LocationFix.objects.create(
        user_id=station.user_id, at=timezone.now(), location=point,
        status=station.status, source="ncs",
    )  # fmt: skip


def set_location(net, by, station_id, lat, lon):
    """Net control pins a checked-in station on the map."""
    from apps.core import places

    pinned = _point(lat, lon)
    if pinned is None:
        raise NetError("Click the map to pin the station.")
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = _open_station(net, station_id)
        station.location, station.location_source = pinned, Station.LocationSource.PINNED
        station.save(update_fields=["location", "location_source"])
        _trail_pin(station, pinned)
        if station.location_text:
            places.remember(station.location_text, pinned.y, pinned.x, source=Place.Source.PINNED)
        return _log(
            net,
            K.STATUS,
            f"Location pinned ({pinned.y:.4f}, {pinned.x:.4f})",
            station.label,
            by=by,
        )


ETA_MAX_MINUTES = 12 * 60


def self_check_in(net, user, kind="fixed", location_text=""):
    """Someone checks themselves in with the net's check-in link (owner request 2026-12-10):
    signed in, by their display name, no radio needed; on a radio net marked online. They're
    on the roster at once; net control can check them out like anyone. Returns
    (station, created)."""
    from apps.accounts.callsigns import chat_name

    status, telemetry, label = _kind(kind)[:3]
    location_text = " ".join((location_text or "").split())[:200]
    name = chat_name(user)
    where, source = None, ""
    if location_text:
        from apps.core import places

        known = places.find(location_text)
        if known:
            where, source = Point(known[1], known[0], srid=4326), Station.LocationSource.GEOCODED
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        mine = own_station(net, user)
        if mine is not None:
            return mine, False
        if net.stations.filter(
            checked_out_at__isnull=True, callsign="", name__iexact=name
        ).exists():
            raise NetError(f"Someone named {name} is already checked in. Ask net control.")
        station = Station.objects.create(
            net=net, user=user, name=name, status=status, telemetry=telemetry,
            location_text=location_text, location=where, location_source=source,
            checked_in_at=timezone.now(), created_by=user, online=True,
        )  # fmt: skip
        how = "" if net.service == Net.Service.CHAT else " (online)"
        _log(net, K.CHECK_IN, _station_text(label, location_text) + f" · checked in{how}",
             name, by=user)  # fmt: skip
    if location_text and where is None:
        from .tasks import locate_station

        transaction.on_commit(lambda: locate_station.delay(station.pk))
    return station, True


def own_station(net, user):
    """The person's open check-in on this net, or None."""
    if not getattr(user, "is_authenticated", False):
        return None
    return net.stations.filter(user=user, checked_out_at__isnull=True).first()


# The statuses someone can depart with (owner request 2026-12-08).
DEPART_STATUSES = {
    "in_service": "In service",
    "responding": "Responding",
    "mobile": "Mobile",
    "on_site": "On site",
}


def depart(net, user, destination, eta_minutes=None, status_label=""):
    """A checked-in person tells net control they're departing for somewhere (owner request
    2026-12-08): logged, and shown on the roster until they arrive."""
    destination = " ".join((destination or "").split())[:200]
    if not destination:
        raise NetError("Say where you're going.")
    eta = None
    if eta_minutes not in (None, ""):
        try:
            eta = int(eta_minutes)
        except (TypeError, ValueError) as exc:
            raise NetError("ETA is a number of minutes.") from exc
        if not 1 <= eta <= ETA_MAX_MINUTES:
            raise NetError(f"ETA is 1 to {ETA_MAX_MINUTES} minutes.")
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = own_station(net, user)
        if station is None:
            raise NetError("You aren't checked in to this net.")
        now = timezone.now()
        station.en_route_to, station.en_route_since = destination, now
        station.en_route_eta = now + timedelta(minutes=eta) if eta else None
        station.save(update_fields=["en_route_to", "en_route_since", "en_route_eta"])
        text = f"for {destination}" + (f" · ETA {eta} min" if eta else "")  # "Departing …"
        if status_label:
            text += f" · {status_label}"
        return _log(net, K.DEPARTING, text, station.label, by=user, at=now)


def en_route_info(station):
    """For the person's own My status menu."""
    if station is None or not station.en_route_to:
        return None
    iso = lambda t: t.isoformat().replace("+00:00", "Z") if t else None  # noqa: E731
    return {"to": station.en_route_to, "since": iso(station.en_route_since),
            "eta": iso(station.en_route_eta)}  # fmt: skip


def arrive(net, by, station_id=None):
    """The station arrived where it was going: its own button, or net control's (heard on
    the air). Returns (log entry, destination)."""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = _open_station(net, station_id) if station_id else own_station(net, by)
        if station is None:
            raise NetError("You aren't checked in to this net.")
        if not station.en_route_to:
            raise NetError(f"{station.label} isn't on the way anywhere.")
        destination = station.en_route_to
        station.en_route_to, station.en_route_since, station.en_route_eta = "", None, None
        station.save(update_fields=["en_route_to", "en_route_since", "en_route_eta"])
        entry = _log(net, K.ARRIVED, f"at {destination}", station.label, by=by)  # "Arrived …"
        return entry, destination


_FREQ_ONLY_RE = re.compile(
    r"^\s*(\d{1,4}\.\d{1,4})\s*(?:mhz)?\s*(?:[·•\-–—,]\s*)?([a-z0-9/]{3,10})?\s*$", re.I
)


def describe_frequency(net, text):
    """(label, MHz or None) for where a station moved to: a GMRS channel ("ch 7", "channel
    18R", "GMRS 7"; on a GMRS net a bare "7" too) -> "462.7125 MHz · GMRS channel 7"; a
    frequency ("146.52", "147.12 w4xyz") -> "146.5200 MHz" (with the repeater when it's
    one of the site's); anything else (a talkgroup, "phone") as typed."""
    text = " ".join((text or "").split())[:200]
    if not text:
        raise NetError("Say where: a frequency (146.52) or a GMRS channel (ch 7).")
    if gmrs.named(text) or (net.service == Net.Service.GMRS and gmrs.clean(text)):
        channel = gmrs.clean(text)
        mhz = gmrs.CHANNELS[channel]
        if net.service == Net.Service.GMRS:
            return gmrs.label(channel), mhz
        return f"{mhz:.4f} MHz · GMRS channel {channel}", mhz
    m = _FREQ_ONLY_RE.match(text)
    if m:
        mhz = Decimal(m.group(1)).quantize(Decimal("0.0001"))
        if Decimal(1) <= mhz < Decimal(3000):
            found = Repeater.objects.filter(frequency_mhz=mhz, is_active=True)
            call = (m.group(2) or "").upper()
            repeater = found.filter(callsign=call).first() if call else None
            if repeater is None and not call and found.count() == 1:
                repeater = found.first()
            label = f"{mhz:.4f} MHz" + (f" · {repeater.callsign}" if repeater else "")
            return label, mhz
    return text, None


def off_frequency(net, by, text, station_id=None):
    """A station moves off the net frequency (owner request 2026-12-12): its own button, or
    net control's (heard on the air). Logged, and shown on the roster until it's back."""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        if net.is_chat:
            raise NetError("A chat net has no frequency.")
        station = _open_station(net, station_id) if station_id else own_station(net, by)
        if station is None:
            raise NetError("You aren't checked in to this net.")
        label, mhz = describe_frequency(net, text)
        now = timezone.now()
        station.off_freq_to, station.off_freq_mhz, station.off_freq_since = label, mhz, now
        station.save(update_fields=["off_freq_to", "off_freq_mhz", "off_freq_since"])
        if mhz is not None:  # FR-62: the repeater(s) on that frequency
            from . import lastused

            lastused.record(lastused.on_frequency(mhz), now, "net", station.label)
        return _log(net, K.OFF_FREQUENCY, f"to {label}", station.label, by=by, at=now)


def on_frequency(net, by, station_id=None):
    """The station is back on the net frequency."""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = _open_station(net, station_id) if station_id else own_station(net, by)
        if station is None:
            raise NetError("You aren't checked in to this net.")
        if not station.off_freq_to:
            raise NetError(f"{station.label} is already on the net frequency.")
        was, since = station.off_freq_to, station.off_freq_since
        station.off_freq_to, station.off_freq_mhz, station.off_freq_since = "", None, None
        station.save(update_fields=["off_freq_to", "off_freq_mhz", "off_freq_since"])
        minutes = max(1, round((timezone.now() - since).total_seconds() / 60))
        return _log(net, K.ON_FREQUENCY, f"from {was} after {minutes} min", station.label, by=by)


def _station_ref(net, text):
    """A station named in the log: a callsign (checked), or a name on a chat net; or ""."""
    if net.service == Net.Service.CHAT:
        return " ".join((text or "").split())[:150]
    return clean_callsign(text) if (text or "").strip() else ""


def add_note(net, by, callsign, text, traffic=False, to="", place="", lat=None, lon=None):
    """A net log line: station callsign (optional) plus free text (FR-129). Traffic can name
    the station it's for (optional). Net control can put it on the net map: a spot pinned,
    or a place typed (a known place now, else looked up in the background)."""
    from apps.core import places

    text = (text or "").strip()
    if not text:
        raise NetError("Type something to log.")
    call = _station_ref(net, callsign)
    to = _station_ref(net, to) if traffic else ""
    place = " ".join((place or "").split())[:200]
    where = _point(lat, lon)
    if where is None and place:
        known = places.find(place)
        if known:
            where = Point(known[1], known[0], srid=4326)
    elif where is not None and place:
        places.remember(place, where.y, where.x, source=Place.Source.PINNED)
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        entry = _log(net, K.TRAFFIC if traffic else K.NOTE, text[:2000], call, by=by)
        fields = []
        if to:
            entry.to_station = to
            fields.append("to_station")
        if where is not None or place:
            entry.location, entry.location_text = where, place
            fields += ["location", "location_text"]
        if fields:
            entry.save(update_fields=fields)
    if place and where is None:
        from .tasks import locate_note

        transaction.on_commit(lambda: locate_note.delay(entry.pk))
    return entry


NOTE_KINDS = (K.NOTE, K.TRAFFIC)


def locate_note(net, by, entry_id, lat, lon):
    """Net control pins a log note (or traffic) on the net map, or moves its pin."""
    pinned = _point(lat, lon)
    if pinned is None:
        raise NetError("Click the map to pin the note.")
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        entry = net.log.filter(pk=entry_id, kind__in=NOTE_KINDS).first()
        if entry is None:
            raise NetError("That log line isn't a note.")
        entry.location = pinned
        entry.save(update_fields=["location"])
        # A log line of its own, so everyone's screen refreshes (and it's on the record).
        return _log(
            net, K.NOTE, f"Note from {timezone.localtime(entry.at):%H:%M:%S} pinned on the map "
            f"({pinned.y:.4f}, {pinned.x:.4f})", entry.station_callsign, by=by,
        )  # fmt: skip


def station_id(net, by):
    """NCS gave the station identification (FCC §97.119: every 10 minutes and at the end).
    Logged with the NCS callsign; the header's countdown restarts from it."""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        shift = net.current_shift()
        call = (shift.callsign if shift else "") or operating_as(net, by)
        return _log(net, K.STATION_ID, "Station identification given", call, by=by)


FREQ_RE = re.compile(
    r"^\s*(\d{1,4}(?:\.\d{1,4})?)\s*(?:mhz)?\s*(?:[·•\-–—,]\s*)?([a-z0-9/]{3,10})?", re.I
)


def parse_channel(net, text):
    """GMRS: (channel, Decimal MHz, Repeater or None) from "18", "ch 18R", "18R · WRQB638".
    An R channel links the net's (or the only) repeater on that output frequency."""
    channel = gmrs.clean(text)
    if channel is None:
        raise NetError("Choose a GMRS channel: 1–22, or 15R–22R through a repeater.")
    mhz = gmrs.CHANNELS[channel]
    repeater = None
    if channel.endswith("R"):
        found = Repeater.objects.filter(frequency_mhz=mhz, is_active=True)
        words = (text or "").replace("·", " ").split()
        named = [w.upper() for w in words[1:] if not w.upper().startswith("CH")]
        if named:
            repeater = found.filter(callsign__in=named).first()
        else:
            own = list(found.filter(nets=net)) or list(found)
            repeater = own[0] if len(own) == 1 else None
    return channel, mhz, repeater


def parse_frequency(net, text):
    """(Decimal MHz, Repeater or None) from what net control typed or picked: "146.88",
    "146.8800 MHz · W4SHL", "147.12 w4xyz". A matching repeater is linked."""
    m = FREQ_RE.match(text or "")
    if not m:
        raise NetError("Type a frequency in MHz, like 146.880.")
    try:
        mhz = Decimal(m.group(1)).quantize(Decimal("0.0001"))
    except InvalidOperation:
        raise NetError("Type a frequency in MHz, like 146.880.") from None
    if not Decimal(1) <= mhz < Decimal(3000):
        raise NetError("That doesn't look like a frequency in MHz.")
    found = Repeater.objects.filter(frequency_mhz=mhz, is_active=True)
    call = (m.group(2) or "").upper()
    if call:
        repeater = found.filter(callsign=call).first()
    else:
        own = list(found.filter(nets=net)) or list(found)
        repeater = own[0] if len(own) == 1 else None
    return mhz, repeater


def set_frequency(net, by, text, qsy=False):
    """Net control marks the frequency the net is on, or QSYs (moves) it to a new one."""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        if net.is_chat:
            raise NetError("A chat net has no frequency.")
        # GMRS nets pick a channel; on any other net, "ch 7" / "channel 7" / "GMRS 7" is
        # read as that GMRS channel's frequency too (owner request 2026-12-12).
        if net.service == Net.Service.GMRS:
            channel, mhz, repeater = parse_channel(net, text)
        elif gmrs.named(text):  # kept as its frequency: only a GMRS net has a channel
            channel, mhz, repeater = "", gmrs.CHANNELS[gmrs.clean(text)], None
        else:
            channel, (mhz, repeater) = "", parse_frequency(net, text)
        before = net.frequency_label
        if (net.channel, net.frequency_mhz, net.frequency_repeater_id) == (
            channel,
            mhz,
            repeater and repeater.pk,
        ):
            raise NetError(
                "The net is already on that channel." if channel
                else "The net is already on that frequency."
            )  # fmt: skip
        net.channel, net.frequency_mhz, net.frequency_repeater = channel, mhz, repeater
        net.modified_by = by
        net.save(
            update_fields=[
                "channel", "frequency_mhz", "frequency_repeater", "modified_by", "modified_at",
            ]
        )  # fmt: skip
        after = net.frequency_label
        if qsy and before:
            text = f"QSY from {before} to {after}"
        else:
            text = f"Net on {after}"
        shift = net.current_shift()
        call = (shift.callsign if shift else "") or operating_as(net, by)
        return _log(net, K.FREQUENCY, text, call, by=by)


def last_station_id(net):
    """When the last station ID was given (the net's activation, and making it active again
    after standby, count as one)."""
    entry = net.log.filter(kind__in=[K.STATION_ID, K.RESUMED]).order_by("-at").first()
    return entry.at if entry else net.activated_at


def report_text(report):
    from apps.reports.feed import spotter_item

    item = spotter_item(report)
    text = item["label"]
    if item["magnitude"]:
        text += f" {item['magnitude']}"
    if item["place"]:
        text += f" — {item['place']}"
    if item["test"]:
        text = "TEST · " + text
    return text


def attach_report(net, report, by=None, added="auto"):
    """Put a report in the net's queue (once). Returns the queue row, or None if it was
    already there."""
    with transaction.atomic():
        try:
            with transaction.atomic():
                row = NetReport.objects.create(
                    net=net, report=report, added=added, added_at=timezone.now(), added_by=by
                )
        except IntegrityError:
            return None
        how = " (added by net control)" if added == "manual" else ""
        _log(
            net,
            K.REPORT_RECEIVED,
            report_text(report) + how,
            report.reporter_callsign,
            report=report,
            by=by,
        )
        return row


def _queue_row(net, row_id):
    row = (
        NetReport.objects.select_for_update()
        .select_related("report")
        .filter(net=net, pk=row_id)
        .first()
    )
    if row is None:
        raise NetError("That report isn't in this net's queue.")
    return row


DISPOSITION_LABELS = {
    "relayed": "Relayed to NWS",
    "not_relayed": "Not relayed",
    "rejected": "Rejected",
}


def _refresh_slack(report):
    """Re-draw the report's Slack post (relayed / rejected / back to plain), after commit."""
    from apps.slack.tasks import refresh_spotter_post

    transaction.on_commit(lambda: refresh_spotter_post.delay(report.pk))


def _withdraw_slack(report):
    """Net control rejected it (owner decision 2026-12-10): take its post out of Slack (bot
    mode deletes the post, its replies and photos; webhook posts can't be deleted)."""
    from apps.slack.tasks import withdraw_spotter_post

    transaction.on_commit(lambda: withdraw_spotter_post.delay(report.pk))


def _restore_slack(report):
    """A rejection undone: post it again (or redraw the post still there)."""
    from apps.slack.tasks import restore_spotter_post

    transaction.on_commit(lambda: restore_spotter_post.delay(report.pk))


def _set_rejected(report, by, label):
    if label:
        report.rejected_at, report.rejected_by, report.rejected_reason = timezone.now(), by, label
    else:
        report.rejected_at, report.rejected_by, report.rejected_reason = None, None, ""
    report.save(update_fields=["rejected_at", "rejected_by", "rejected_reason", "modified_at"])


def disposition(net, by, row_id, value, reason=None, note=""):
    """What net control did with a report (FR-67; owner decision 2026-12-02): relayed to
    NWS; not relayed, with a reason; or rejected, with a reason, which hides the report from
    the map, the lists and its Slack post. Relaying also marks the Slack post. Allowed after
    the net is secured, too. Rejecting deletes the report's Slack post (bot mode; owner
    decision 2026-12-10); undoing it posts it again."""
    note = (note or "").strip()[:500]
    if value not in DISPOSITION_LABELS:
        raise NetError("Choose Relayed to NWS, Not relayed or Reject.")
    if value == "relayed":
        reason = None
    else:
        if reason is None or not reason.is_active or reason.applies_to != value:
            raise NetError(
                "Choose why it wasn't relayed."
                if value == "not_relayed"
                else "Choose why it's rejected."
            )
        if reason.note_required and not note:
            raise NetError(f"Add a note for “{reason.label}”.")
    with transaction.atomic():
        row = _queue_row(net, row_id)
        before = row.disposition
        row.disposition = value
        row.reason = reason
        row.disposition_note = note
        row.disposition_at = timezone.now()
        row.disposition_by = by
        row.save(
            update_fields=[
                "disposition",
                "reason",
                "disposition_note",
                "disposition_at",
                "disposition_by",
            ]
        )
        label = DISPOSITION_LABELS[value] + (f" ({reason.label})" if reason else "")
        if value == "rejected":
            _set_rejected(row.report, by, reason.label + (f": {note}" if note else ""))
        elif before == "rejected":
            _set_rejected(row.report, by, "")
        if value == "rejected" and before != "rejected":
            _withdraw_slack(row.report)
        elif before == "rejected" and value != "rejected":
            _restore_slack(row.report)  # posted again, marked relayed when it is
        elif "relayed" in (value, before):
            _refresh_slack(row.report)
        text = f"{label}: {report_text(row.report)}"
        if note:
            text += f". {note}"
        return _log(
            net,
            K.REPORT_DISPOSITION,
            text,
            row.report.reporter_callsign,
            report=row.report,
            by=by,
        )


def undo_disposition(net, by, row_id):
    """Back to new: a mistaken click, or a rejected report that should be shown again."""
    with transaction.atomic():
        row = _queue_row(net, row_id)
        before = row.disposition
        if not before:
            return None
        row.disposition, row.reason, row.disposition_note = "", None, ""
        row.disposition_at, row.disposition_by = None, None
        row.save(
            update_fields=[
                "disposition",
                "reason",
                "disposition_note",
                "disposition_at",
                "disposition_by",
            ]
        )
        if before == "rejected":
            _set_rejected(row.report, by, "")
            _restore_slack(row.report)
        elif before == "relayed":
            _refresh_slack(row.report)
        return _log(
            net,
            K.REPORT_DISPOSITION,
            f"Undone ({DISPOSITION_LABELS[before]}): {report_text(row.report)}",
            row.report.reporter_callsign,
            report=row.report,
            by=by,
        )


def set_task(net, by, task_id, done):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        task = net.tasks.filter(pk=task_id).first()
        if task is None:
            raise NetError("No such checklist item.")
        if bool(task.done_at) == bool(done):
            return None
        task.done_at = timezone.now() if done else None
        task.done_by = by if done else None
        task.save(update_fields=["done_at", "done_by"])
        text = f"✓ {task.label}" if done else f"Unticked: {task.label}"
        return _log(net, K.CHECKLIST, text, operating_as(net, by), by=by)


def note_report_edit(report, edit):
    """A sender edited a report in an active net's queue (FR-66): say so in the net log.
    Only the public changes are spelled out (any approved user can read the log)."""
    from apps.reports.editing import summary

    public = summary(edit.changes, public_only=True)
    private = [c["field"].lower() for c in edit.changes if not c.get("public")]
    text = f"Report #{report.pk} edited by its sender"
    if public:
        text += f": {public}"
    if private:
        text += f"{'; ' if public else ': '}{' and '.join(private)} changed (see Details)"
    rows = NetReport.objects.filter(report=report, net__status__in=Net.OPEN).select_related("net")
    for row in rows:
        _log(
            row.net,
            LogEntry.Kind.REPORT_EDITED,
            text[:1000],
            callsign=report.reporter_callsign,
            report=report,
            by=edit.edited_by,
        )
