"""Drawing order of the live map's layers (owner request 2026-12-07): which layer draws on
top of which. Administrators set the site default in Config → Map → Map layers (stored in
core_site_setting "map.layer_order", top layer first); each user can reorder their own in
the map's Layers tool (kept with their display settings), and a layer they haven't placed
falls where the site order puts it (live-map.js).

Keys: the built-in layers below, "pf:<id>" for a site-wide placefile placed on its own, and
"pf:*" for every placefile not placed individually (new ones, and users' own); "pl:*" for the
place lists (FR-90/91), people's own and the public ones.
"""

from .models import SiteSetting

KEY = "map.layer_order"
BUILTIN = [
    ("myPlaces", "My places (Home / Work)"),
    ("pl:*", "Place lists (people's own and public ones)"),
    ("netKeyPoints", "Net key points: ICS posts, staging areas (net map)"),
    ("netNotes", "Net log notes (net map)"),
    ("stations", "Net stations (net map)"),
    ("people", "People positions (best known, some guesswork)"),
    ("aprs", "APRS stations"),
    ("aprsWx", "APRS weather"),
    ("aprsPower", "APRS power and coverage"),
    ("netReports", "The net's reports (net map)"),
    ("reports", "Storm reports"),
    ("repeaters", "Repeaters"),
    ("uls", "Radio operators (FCC licenses: amateur, GMRS)"),
    ("outlooks", "Outlooks: HWO and flood discussions (AHD)"),
    ("gauges", "River gauges"),
    ("obs", "Surface observations"),
    ("pf:*", "Placefiles (any not placed on their own, and users' own)"),
    ("alerts", "Alerts"),
    ("mds", "SPC mesoscale discussions"),
    ("spc", "SPC outlook"),
    ("nwr", "NOAA Weather Radio coverage (counties)"),
    ("radar", "Radar"),
    ("cwas", "NWS office areas (CWA)"),
    ("districts", "Coordination districts"),
]
DEFAULT = [k for k, _ in BUILTIN]
LABELS = dict(BUILTIN)


def _placefiles():
    from apps.placefiles.models import Placefile

    return {
        f"pf:{pk}": name
        for pk, name in Placefile.objects.filter(owner__isnull=True).values_list("id", "name")
    }


def labels():
    """{key: label} for every key the order may hold."""
    return {**LABELS, **{k: f"Placefile: {n}" for k, n in _placefiles().items()}}


def get():
    """The site order, top first: the saved one (unknown keys dropped), with any built-in
    layer missing from it put back where the default has it."""
    row = SiteSetting.objects.filter(key=KEY).first()
    saved = row.value if row and isinstance(row.value, list) else []
    known = set(labels())
    order = []
    for key in saved:
        if isinstance(key, str) and key in known and key not in order:
            order.append(key)
    for i, key in enumerate(DEFAULT):
        if key not in order:
            order.insert(_slot(order, DEFAULT, i), key)
    return order


def _slot(order, reference, i):
    """Where reference[i] goes in order: after the nearest layer above it in reference that
    order has, else before the nearest one below it, else at the bottom."""
    above = next((k for k in reversed(reference[:i]) if k in order), None)
    if above is not None:
        return order.index(above) + 1
    below = next((k for k in reference[i + 1 :] if k in order), None)
    return order.index(below) if below is not None else len(order)


def save(keys, by=None):
    known = set(labels())
    clean = []
    for key in keys:
        if key in known and key not in clean:
            clean.append(key)
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": clean, "updated_by": by})
    return get()


def reset(by=None):
    SiteSetting.objects.filter(key=KEY).delete()
