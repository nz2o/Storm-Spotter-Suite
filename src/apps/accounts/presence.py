"""A person's status and live tracking on the map (FR-85/86/87; owner decisions 2026-12-07
and 2026-12-08).

**Status** (chosen on the map, kept with the account): Offline (not shown); Mobile,
Responding, On site (start live tracking); In service (travelling: asks whether to track);
Home (the Home place, else the ZIP centre); Work (Work, else Home, else ZIP); ULS (later).

**Live tracking** follows the device and records its position at most once a minute. It's
started by a moving status, the map's Start button, or at sign-in (the person chooses: start,
don't, or ask), and stopped at will. Stopping keeps the history.

**Recording**: an administrator chooses (Config → Map → Location tracking) whether positions
are recorded whenever tracking is on (default) or only while the person is checked in to the
active net. Each recorded position updates the live dot and is added to the history
(LocationFix), kept for the person's choice of 5 days up to the site's limit (default 30),
then deleted by a daily job.

**The live dot** shows the latest recorded position, coloured by age (green < 5 min,
yellow < 15, red < 1 h, gray after) until the person's age-out (15 min to 24 h, default
1 h), then isn't shown. Net control sees it, with the status, while the person is checked
in to the active net.

**Home and Work are static** (owner decision 2026-12-08): with either status the person's
position is their saved place from the profile (Home: Home, else the ZIP centre; Work:
Work, else Home, else ZIP), never the device, with live tracking on or off. It doesn't
age, and is what net control sees while they're checked in. With tracking on, arriving at
the place is recorded once in the history. The places are shown to no one otherwise.
"""

from datetime import timedelta

from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.core.models import SiteSetting

from .models import LocationFix, UserPresence

MIN_INTERVAL = timedelta(seconds=55)  # the browser sends at most once a minute
AVAILABLE = [s for s in UserPresence.Status.values if s != UserPresence.Status.ULS]
NOT_TRACKED = ("offline", "uls")
STATIC = ("home", "work")  # tracked at the saved place, not the device

CONFIG_KEY = "location.settings"
RECORD_MODES = {
    "always": "Whenever live tracking is on",
    "net": "Only while checked in to an active net",
}
HISTORY_LIMIT_CHOICES = [5, 7, 14, 30, 60, 90, 180, 365]
CONFIG_DEFAULTS = {"record_mode": "always", "history_days": 30}


class PresenceError(Exception):
    pass


# --- site settings ------------------------------------------------------------------------


def config():
    row = SiteSetting.read(CONFIG_KEY)
    value = dict(CONFIG_DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in CONFIG_DEFAULTS})
    if value["record_mode"] not in RECORD_MODES:
        value["record_mode"] = CONFIG_DEFAULTS["record_mode"]
    if value["history_days"] not in HISTORY_LIMIT_CHOICES:
        value["history_days"] = CONFIG_DEFAULTS["history_days"]
    return value


def save_config(by=None, **changes):
    value = config()
    value.update({k: v for k, v in changes.items() if k in CONFIG_DEFAULTS})
    SiteSetting.objects.update_or_create(
        key=CONFIG_KEY, defaults={"value": value, "updated_by": by}
    )


def history_choices():
    """What a person may pick: 5 days up to the site's limit."""
    limit = config()["history_days"]
    return [d for d in HISTORY_LIMIT_CHOICES if d <= limit] or [limit]


def history_days(presence):
    limit = config()["history_days"]
    chosen = presence.history_days or limit
    return max(5, min(chosen, limit))


# --- presence -----------------------------------------------------------------------------


def get(user):
    return UserPresence.objects.filter(user=user).first() or UserPresence(user=user)


def checked_in(user):
    """This person's open check-in on an open net (the latest, if on several), or None."""
    from apps.nets.models import Net, Station

    return (
        Station.objects.filter(user=user, checked_out_at__isnull=True, net__status__in=Net.OPEN)
        .order_by("-checked_in_at")
        .first()
    )


def records(user, presence=None):
    """Would a position sent now be recorded? Always while they have a distress call open
    (FR-164), whatever the record mode."""
    presence = presence or get(user)
    if not presence.tracking:
        return False
    if config()["record_mode"] == "always" or checked_in(user) is not None:
        return True
    from .distress import open_call

    return open_call(user) is not None


# One live tracker per account (owner request 2026-12-25): each browser sends a random id of
# its own ("device"); the one that started tracking (claim) is the tracker, and positions
# from any other are ignored and it's told so (trackerElsewhere), so a computer with the map
# open doesn't send its own position over the phone's. Kept in the cache, not the database:
# if it's lost, the next browser to send becomes the tracker. A tracker that has sent
# nothing for TRACKER_STALE gives way to the next.
TRACKER_KEY = "presence:tracker:{}"
TRACKER_TTL = 24 * 3600
TRACKER_STALE = timedelta(minutes=10)


def _tracker(user, presence, device, claim, sending, now):
    """(this device may send positions, another device is the tracker). Only a claim or a
    position takes the tracker's place; a plain status check never does."""
    from django.core.cache import cache

    if not device:
        return True, False  # a page from before this: as before
    key = TRACKER_KEY.format(user.pk)
    current = cache.get(key)
    if current == device:
        return True, False
    stale = presence.located_at is None or now - presence.located_at > TRACKER_STALE
    if claim or (sending and (current is None or stale)):
        cache.set(key, device, TRACKER_TTL)
        return True, False
    if current is None:
        return True, False
    return False, True


def update(
    user, status=None, tracking=None, lat=None, lon=None, accuracy=None, now=None,
    device=None, claim=False,
):  # fmt: skip
    """Change the status and/or live tracking, and record a position when one is sent and
    tracking records now. device/claim: which browser sends (see TRACKER_KEY). Returns
    {"status", "tracking", "record", "share", "trackerElsewhere"}."""
    now = now or timezone.now()
    presence = get(user)
    device = str(device)[:64] if device else ""
    if status is not None:
        if status not in AVAILABLE:
            raise PresenceError("That status isn't available.")
        presence.status = status
        if status in UserPresence.MOVING:
            presence.tracking = True
        elif status in NOT_TRACKED:
            presence.tracking = False  # Home and Work keep tracking as it was
    if tracking is not None and presence.status != UserPresence.Status.OFFLINE:
        presence.tracking = bool(tracking)
    elif tracking and presence.status == UserPresence.Status.OFFLINE:
        presence.status, presence.tracking = UserPresence.Status.MOBILE, True
    if presence.status in NOT_TRACKED:
        presence.tracking = False
    if presence.tracking:
        sending = lat is not None and lon is not None
        allowed, elsewhere = _tracker(user, presence, device, claim, sending, now)
        if not allowed:
            lat = lon = None  # another browser is the tracker: not this one's position
    else:
        from django.core.cache import cache

        cache.delete(TRACKER_KEY.format(user.pk))
        elsewhere = False
    record = records(user, presence)
    if presence.status in STATIC:
        # The saved place, not the device: record it once on arriving there.
        point = static_place(user, presence.status) if record else None
        if point is not None and (
            presence.location is None or not presence.location.equals_exact(point, 1e-7)
        ):
            presence.location, presence.located_at, presence.accuracy_m = point, now, None
            presence.source = ""
            presence.save()
            LocationFix.objects.create(user=user, at=now, location=point, status=presence.status)
            return _result(presence, record, user, elsewhere)
    elif record and lat is not None and lon is not None:
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError) as exc:
            raise PresenceError("Bad position.") from exc
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise PresenceError("Bad position.")
        if presence.located_at is None or now - presence.located_at >= MIN_INTERVAL:
            try:
                acc = max(0, min(int(float(accuracy)), 100000)) if accuracy else None
            except (TypeError, ValueError):
                acc = None
            point = Point(lon, lat, srid=4326)
            presence.location, presence.located_at, presence.accuracy_m = point, now, acc
            presence.source = ""
            presence.save()
            LocationFix.objects.create(
                user=user, at=now, location=point, accuracy_m=acc, status=presence.status
            )
            from .distress import moved

            moved(user, now)  # an open distress call follows them (FR-164)
            return _result(presence, record, user, elsewhere)
    presence.save()
    return _result(presence, record, user, elsewhere)


def _result(presence, record, user, elsewhere=False):
    from apps.nets.service import en_route_info

    station = checked_in(user)
    return {
        "status": presence.status,
        "tracking": presence.tracking,
        "trackerElsewhere": elsewhere,
        "record": record,
        "share": station is not None,
        "enRoute": en_route_info(station),
    }


def clean_ssids(text):
    """ "9, -7 0" → "0,7,9" (0 = no SSID); "" = any SSID."""
    out = set()
    for token in (text or "").replace(",", " ").split():
        token = token.lstrip("-")
        if not token.isdigit() or int(token) > 15:
            raise PresenceError("SSIDs are numbers from 0 to 15, e.g. 7, 9.")
        out.add(int(token))
    return ",".join(str(n) for n in sorted(out))


APRS_MESSAGES = {
    "off": "Off",
    "to": "Messages to me",
    "from": "Messages from me",
    "both": "Messages to and from me",
}


def aprs_calls(user, presence):
    """The APRS stations followed for this person (FR-174): their own callsign with the
    SSIDs they chose ("NZ2O-9", "NZ2O" for SSID 0), or "NZ2O-*" for any."""
    if not presence.aprs_live:
        return []
    return my_stations(user, presence)


def aprs_message_calls(user, presence):
    """(to, from): the stations whose messages are kept for this person (FR-176)."""
    choice = presence.aprs_messages
    if choice not in ("to", "from", "both"):
        return [], []
    calls = my_stations(user, presence)
    return (calls if choice in ("to", "both") else []), (
        calls if choice in ("from", "both") else []
    )


def my_stations(user, presence):
    """Their own callsign with the SSIDs they chose, or CALL-* for any."""
    call = (user.callsign or "").strip().upper()
    if not call or "/" in call:
        return []
    if not presence.aprs_ssids:
        return [f"{call}-*"]
    return [call if s == "0" else f"{call}-{s}" for s in presence.aprs_ssids.split(",")]


def save_settings(user, at_sign_in=None, age_out=None, days=None, aprs_live=None,
                  aprs_ssids=None, aprs_messages=None):  # fmt: skip
    presence = get(user)
    if aprs_messages is not None:
        if aprs_messages not in APRS_MESSAGES:
            raise PresenceError("Unknown choice.")
        presence.aprs_messages = aprs_messages
    if aprs_ssids is not None:
        presence.aprs_ssids = clean_ssids(aprs_ssids)
    if aprs_live is not None:
        presence.aprs_live = bool(aprs_live)
    if at_sign_in is not None:
        if at_sign_in not in UserPresence.AtSignIn.values:
            raise PresenceError("Unknown choice.")
        presence.at_sign_in = at_sign_in
    if age_out is not None:
        if int(age_out) not in UserPresence.AGE_OUT_CHOICES:
            raise PresenceError("Unknown age-out.")
        presence.age_out_minutes = int(age_out)
    if days is not None:
        days = int(days)
        if days not in history_choices():
            raise PresenceError("Pick a history length from the list.")
        presence.history_days = days
    presence.save()
    return presence


APRS_DEVICE_WINS = timedelta(minutes=2)


def record_aprs(user, lat, lon, heard_at, accuracy=None, now=None):
    """A position heard from the person's APRS station (FR-174), from apps.aprs.live. Goes
    into the live dot and history like a device position, with the same record mode; their
    Home or Work status keeps them at the saved place, and a device position from the last
    2 minutes wins. Offline becomes Mobile: the person asked to be followed on APRS.
    Returns True when it was recorded."""
    now = now or timezone.now()
    presence = get(user)
    if not presence.aprs_live or presence.status in STATIC:
        return False
    if heard_at > now + timedelta(minutes=1):
        return False
    from .distress import moved, open_call

    if config()["record_mode"] != "always" and checked_in(user) is None and open_call(user) is None:
        return False
    last = presence.located_at
    if last is not None:
        if heard_at <= last or heard_at - last < MIN_INTERVAL:
            return False
        if presence.source != "aprs" and heard_at - last < APRS_DEVICE_WINS:
            return False
    if presence.status in NOT_TRACKED:
        presence.status = UserPresence.Status.MOBILE
    point = Point(lon, lat, srid=4326)
    presence.location, presence.located_at, presence.accuracy_m = point, heard_at, accuracy
    presence.source = "aprs"
    presence.save()
    LocationFix.objects.create(
        user=user, at=heard_at, location=point, accuracy_m=accuracy, status=presence.status,
        source="aprs",
    )  # fmt: skip
    moved(user, now)  # an open distress call follows them (FR-164)
    return True


def static_place(user, status):
    """Home: Home, else ZIP. Work: Work, else Home, else ZIP. None if none."""
    from .places import for_user

    places = for_user(user)
    kinds = ["work", "home"] if status == "work" else ["home"]
    for kind in kinds:
        if kind in places:
            return places[kind].location
    return getattr(user, "zip_location", None)


def age_colour(seconds):
    """green < 5 min, yellow < 15, red < 1 h, gray after (owner decision 2026-12-08)."""
    if seconds < 300:
        return "green"
    if seconds < 900:
        return "yellow"
    if seconds < 3600:
        return "red"
    return "gray"


def live(presence, now=None):
    """The live dot, or None when there's none or it has aged out:
    {"location", "accuracy", "at", "age", "colour"}."""
    now = now or timezone.now()
    if presence is None or presence.status == UserPresence.Status.OFFLINE:
        return None
    if presence.status in STATIC:
        point = static_place(presence.user, presence.status)
        if point is None:
            return None
        return {"location": point, "accuracy": None, "at": None, "age": None,
                "colour": "static"}  # fmt: skip
    if presence.location is None or presence.located_at is None:
        return None
    age = (now - presence.located_at).total_seconds()
    if age > presence.age_out_minutes * 60:
        return None
    return {"location": presence.location, "accuracy": presence.accuracy_m,
            "at": presence.located_at, "age": age, "colour": age_colour(age),
            "source": presence.source}  # fmt: skip


def for_net(user_ids, now=None):
    """{user_id: {"status", "label", "live"}} for net control (checked-in stations)."""
    now = now or timezone.now()
    out = {}
    rows = UserPresence.objects.filter(user_id__in=[i for i in user_ids if i])
    for p in rows.select_related("user").prefetch_related("user__saved_places"):
        if p.status == UserPresence.Status.OFFLINE:
            continue
        out[p.user_id] = {"status": p.status, "label": p.get_status_display(),
                          "live": live(p, now), "tracking": p.tracking}  # fmt: skip
    return out


def purge(now=None):
    """Delete history older than each person's limit (daily). Returns how many."""
    now = now or timezone.now()
    limit = config()["history_days"]
    deleted = LocationFix.objects.filter(at__lt=now - timedelta(days=limit)).delete()[0]
    shorter = UserPresence.objects.filter(history_days__lt=limit).values_list(
        "user_id", "history_days"
    )
    for user_id, days in shorter:
        deleted += LocationFix.objects.filter(
            user_id=user_id, at__lt=now - timedelta(days=max(5, days))
        ).delete()[0]
    return deleted


def map_config(user, sign_in=False):
    """For the map page's "me" control. sign_in: first map after signing in."""
    from django.urls import reverse

    presence = get(user)
    zip_point = user.zip_location
    dot = live(presence) if presence.status not in STATIC else None
    station = checked_in(user)
    return {
        "presenceUrl": reverse("account_presence"),
        "status": presence.status,
        "tracking": presence.tracking,
        "signIn": presence.at_sign_in if sign_in else "",
        "ageOutMinutes": presence.age_out_minutes,
        "last": {
            "lat": round(dot["location"].y, 6), "lon": round(dot["location"].x, 6),
            "at": dot["at"].isoformat().replace("+00:00", "Z"), "accuracy": dot["accuracy"],
            "source": dot["source"],
        } if dot else None,
        "statuses": [
            [value, label, value in AVAILABLE] for value, label in UserPresence.Status.choices
        ],
        "zip": [round(zip_point.y, 5), round(zip_point.x, 5)] if zip_point else None,
        "zipCode": user.zip_code,
        "profileUrl": reverse("account_profile"),
        "homeWorkUrl": reverse("places-home"),
        "trailUrl": reverse("person-trail", args=[user.pk]),
        "photo": _own_photo(user),
        "recordMode": config()["record_mode"],
        "checkedIn": station is not None,
        "net": _net_config(station, user),
    }  # fmt: skip


def _own_photo(user):
    """Your profile photo for your own marker on the map ("" for none)."""
    from .avatars import map_photos

    return map_photos(user, [user]).get(user.pk, "")


def _net_config(station, user):
    """Checked in to the active net: telling net control you're departing / arrived."""
    if station is None:
        return None
    from django.urls import reverse

    from apps.nets.service import en_route_info

    from .places import for_user

    places = for_user(user)
    return {
        "url": reverse("net-en-route", args=[station.net_id]),
        "callsign": station.label,
        "enRoute": en_route_info(station),
        "home": "home" in places or bool(user.zip_location),
        "work": "work" in places,
    }
