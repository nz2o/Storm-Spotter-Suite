"""Regulars (owner request 2026-12-27): on the net control screen, the people who checked in
to earlier nets of the same kind, for a one-click check-in when net control hears them.

"The same kind of net" (owner decision 2026-12-27): the same net type, the same sponsoring
organization, and held in the same place. Not the net's name. The place:
- amateur radio: a repeater in common with this net's repeaters; with none, the same
  frequency;
- GMRS: the same channel;
- chat: chat nets.
While this net has no repeater, frequency or channel yet, type and organization decide.
Someone who hasn't checked in to one for the window (Config → Nets, default 90 days; net
control can change it for theirs) drops off. People already checked in aren't listed.

County: where they last checked in from, else their FCC license address.
"""

from datetime import timedelta

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from apps.core.models import SiteSetting

from . import config
from .models import STATION_KINDS, Net, Station, kind_of

OVERRIDES_KEY = "nets.regulars"  # {series key: days}, set by net control
NO_COUNTY = "County not known"


def _place(net):
    """Where the net is held, as (kind, value): ("r", repeater ids), ("f", MHz), ("c",
    channel), or ("", None) when it isn't known (or a chat net)."""
    if net.service == Net.Service.CHAT:
        return "", None
    if net.service == Net.Service.GMRS:
        return ("c", net.channel) if net.channel else ("", None)
    repeaters = sorted(net.repeaters.values_list("pk", flat=True))
    if repeaters:
        return "r", repeaters
    if net.frequency_mhz is not None:
        return "f", net.frequency_mhz
    return "", None


def series_key(net):
    kind, value = _place(net)
    if kind == "r":
        value = ",".join(str(v) for v in value)
    where = f"{kind}:{value}" if kind else "-"
    return f"{net.service}:{net.net_type_id or 0}:{net.organization_id or 0}:{where}"


def series(net):
    """Earlier nets of the same kind: type, organization and place (see the top)."""
    others = Net.objects.exclude(pk=net.pk).filter(
        service=net.service, net_type_id=net.net_type_id, organization_id=net.organization_id
    )
    kind, value = _place(net)
    if kind == "r":
        others = others.filter(Q(repeaters__in=value) | Q(frequency_repeater__in=value))
    elif kind == "f":
        others = others.filter(frequency_mhz=value)
    elif kind == "c":
        others = others.filter(channel=value)
    return others.distinct()


def window_days(net):
    row = SiteSetting.read(OVERRIDES_KEY)
    days = (row.value or {}).get(series_key(net)) if row and isinstance(row.value, dict) else None
    return days if days in config.REGULARS_DAYS else config.get()["regulars_days"]


def set_window(net, days, by):
    if days not in config.REGULARS_DAYS:
        raise ValueError("Pick one of the choices.")
    row = SiteSetting.read(OVERRIDES_KEY)
    value = dict(row.value) if row and isinstance(row.value, dict) else {}
    if days == config.get()["regulars_days"]:
        value.pop(series_key(net), None)
    else:
        value[series_key(net)] = days
    SiteSetting.objects.update_or_create(
        key=OVERRIDES_KEY, defaults={"value": value, "updated_by": by}
    )


def regulars(net, days=None):
    """[{label, callsign, name, kind, kind_label, last_seen, nets, county}], A to Z."""
    days = days or window_days(net)
    since = timezone.now() - timedelta(days=days)
    chat = net.service == Net.Service.CHAT
    rows = (
        Station.objects.filter(net__in=series(net), checked_in_at__gte=since)
        .filter(Q(callsign="") if chat else ~Q(callsign=""))
        .order_by("checked_in_at")
        .values("callsign", "name", "user_id", "status", "telemetry", "location", "net_id",
                "checked_in_at")
    )  # fmt: skip
    people = {}
    for r in rows:
        label = r["name"] if chat else r["callsign"]
        key = label.strip().upper()
        if not key:
            continue
        p = people.setdefault(key, {"label": label, "nets": set(), "location": None})
        p.update(
            label=label,
            callsign="" if chat else r["callsign"],
            name=r["name"] or p.get("name", ""),
            kind=kind_of(r["status"], r["telemetry"]),
            last_seen=r["checked_in_at"],
        )
        p["nets"].add(r["net_id"])
        if r["location"] is not None:
            p["location"] = r["location"]
    here = net.stations.filter(checked_out_at__isnull=True)
    present = {
        (s.name if chat else s.callsign).strip().upper() for s in here.only("callsign", "name")
    }
    out = [p for key, p in people.items() if key not in present]
    _counties(out, chat)
    for p in out:
        p["nets"] = len(p["nets"])
        p["kind_label"] = STATION_KINDS.get(p["kind"], STATION_KINDS["fixed"])[2]
        p["more_kind"] = p["kind"] in ("mobile_aprs", "mobile_sn")
        p.pop("location", None)
    out.sort(key=lambda p: p["label"].upper())
    return out


def by_county(rows):
    """[(county, [rows])], counties A to Z, the unknown last."""
    groups = {}
    for p in rows:
        groups.setdefault(p["county"], []).append(p)
    return sorted(groups.items(), key=lambda g: (g[0] == NO_COUNTY, g[0]))


# --- counties ------------------------------------------------------------------------------


def _counties(rows, chat):
    for p in rows:
        p["county"] = _county_at(p["location"]) if p["location"] is not None else ""
    if not chat:
        missing = [p for p in rows if not p["county"] and p["callsign"]]
        if missing:
            found = _license_counties([p["callsign"] for p in missing])
            for p in missing:
                p["county"] = found.get(p["callsign"].upper(), "")
    for p in rows:
        p["county"] = p["county"] or NO_COUNTY


def _county_at(point):
    """ "Jefferson, AL" for a spot: the Census county boundaries (FCC ULS data), else the
    NWS county zones. Cached a week per spot (about 100 m)."""
    key = f"nets:county:{point.y:.3f},{point.x:.3f}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    name = ""
    try:
        from apps.uls.models import Area

        area = Area.objects.filter(kind="county", geom__contains=point).only("name", "state")
        area = area.first()
        if area is not None:
            name = _label(area.name, area.state)
    except Exception:  # noqa: BLE001  no Census boundaries loaded: try the NWS zones
        name = ""
    if not name:
        from apps.alerts.models import Zone

        zone = Zone.objects.filter(zone_type="county", geom__contains=point).first()
        if zone is not None:
            name = _label(zone.name, zone.state)
    cache.set(key, name, 7 * 24 * 3600)
    return name


def _license_counties(callsigns):
    from apps.uls.models import Area, License

    fips = dict(
        License.objects.filter(callsign__in=[c.upper() for c in callsigns])
        .exclude(area_county__isnull=True)
        .exclude(area_county="")
        .values_list("callsign", "area_county")
    )
    if not fips:
        return {}
    names = {
        a.code: _label(a.name, a.state)
        for a in Area.objects.filter(kind="county", code__in=set(fips.values())).only(
            "code", "name", "state"
        )
    }
    return {call.upper(): names.get(code, "") for call, code in fips.items()}


def _label(name, state):
    name = (name or "").removesuffix(" County").strip()
    return f"{name}, {state}" if state else name
