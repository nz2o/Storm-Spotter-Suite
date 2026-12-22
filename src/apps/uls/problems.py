"""Address problems (FR-25, owner request 2026-12-17): licenses in the geocoded states that
didn't get a street-level location (not found, or only the ZIP centre), one row
per address (every spelling of it), so one fix covers everyone filed there. Fixed ones (an
override) and those deliberately left at the ZIP centre or off the map aren't listed."""

from django.contrib.postgres.aggregates import ArrayAgg, BoolOr
from django.core.cache import cache
from django.db.models import Count, Max, Min, Q
from django.db.models.functions import Coalesce

from . import config
from .models import AddressOverride, License, Precision, address_links, format_address

COUNT_CACHE = "uls:problems:count"
COUNT_SECONDS = 600
REASONS = {
    "not_found": "Not found: shown at the ZIP centre",
    "no_zip": "Not found, and no ZIP centre either",
    "po_box": "PO box, and no ZIP centre for it",
}


def base(cfg=None, ignored=False):
    """The problem licenses; with ignored=True, the ones an administrator ignored instead."""
    cfg = cfg or config.get()
    # A PO box at its ZIP centre is as intended, not a problem; one whose ZIP has no centre is.
    query = (
        License.objects.filter(precision__in=[Precision.ZIP, Precision.NONE])
        .exclude(geocode_source="override")
        .exclude(geocode_source="po_box", precision=Precision.ZIP)
    )
    if not cfg["geocode_all"]:
        query = query.filter(state__in=cfg["states"])
    ignore = AddressOverride.objects.filter(action=AddressOverride.Action.IGNORE).values("raw_key")
    return query.filter(raw_key__in=ignore) if ignored else query.exclude(raw_key__in=ignore)


def _reason(row):
    if row["source"] == "po_box":
        return "po_box"
    if row["precision"] == Precision.NONE:
        return "no_zip"
    return "not_found"


# Sorting the list (owner request 2026-12-17): column -> ordering; "-" in the request reverses.
SORTS = {
    "address": ["st", "city", "street"],
    "city": ["city", "st", "street"],
    "zip": ["zip_code", "street"],
    "why": ["source", "precision", "st", "city"],
    "licenses": ["n", "st", "city"],
    "callsign": ["first_call"],
}


def rows(cfg=None, state="", reason="", search="", limit=200, ignored=False, sort="address",
         offset=0):  # fmt: skip
    """(rows, total addresses): each row an address with its licenses' callsigns. sort is a
    SORTS key, "-" first for descending; offset and limit pick a page."""
    query = base(cfg, ignored)
    if state:
        query = query.filter(state=state)
    if reason == "po_box":
        query = query.filter(geocode_source="po_box")
    elif reason == "not_found":
        query = query.exclude(geocode_source="po_box").filter(precision=Precision.ZIP)
    elif reason == "no_zip":
        query = query.exclude(geocode_source="po_box").filter(precision=Precision.NONE)
    if search:
        s = search.strip()
        query = query.filter(
            Q(callsign__iexact=s)
            | Q(street__icontains=s)
            | Q(city__icontains=s)
            | Q(name__icontains=s)
        )
    # Grouped by the normalized address where there is one, so "6902 Hamilton Lane" and
    # "6902 Hamilton Ln" are one row (and one fix covers both spellings).
    grouped = (
        query.annotate(group=Coalesce("norm_key", "raw_key"))
        .values("group")
        .annotate(
            n=Count("usi"),
            raws=ArrayAgg("raw_key", distinct=True),
            calls=ArrayAgg("callsign", order_by="callsign"),
            street=Max("street"),
            po_box=Max("po_box"),
            city=Max("city"),
            st=Max("state"),
            zip_code=Max("zip_code"),
            precision=Max("precision"),
            source=Max("geocode_source"),
            first_call=Min("callsign"),
            is_po_box=BoolOr("po_box_address"),
        )
        .order_by(*_ordering(sort))
    )
    total = grouped.count()
    out = []
    for r in grouped[offset : offset + limit]:
        r["state"] = r.pop("st")
        r["raw_key"] = r["raws"][0]
        r["spellings"] = len(r["raws"])
        r["reason"] = _reason(r)
        r["reason_label"] = REASONS[r["reason"]]
        r["address"] = format_address(
            r["street"], r["po_box"], r["city"], r["state"], r["zip_code"]
        )
        r["maps"], r["maps_label"] = address_links(
            r["street"], r["po_box"], r["city"], r["state"], r["zip_code"], r["is_po_box"]
        )
        out.append(r)
    return out, total


def _ordering(sort):
    desc = sort.startswith("-")
    fields = SORTS.get(sort.lstrip("-"), SORTS["address"])
    if desc:
        fields = [f"-{fields[0]}", *fields[1:]]
    return [*fields, "group"]


def count(cfg=None, ignored=False):
    return (
        base(cfg, ignored)
        .annotate(group=Coalesce("norm_key", "raw_key"))
        .values("group")
        .distinct()
        .count()
    )


def count_cached():
    """For the Config menu badge: refreshed every 10 minutes, and after each run or fix."""
    value = cache.get(COUNT_CACHE)
    if value is None:
        cfg = config.get()
        value = count(cfg) if cfg["enabled"] else 0
        cache.set(COUNT_CACHE, value, COUNT_SECONDS)
    return value


def forget_count():
    cache.delete(COUNT_CACHE)


def overrides():
    """Every fix (not the ignored ones: they have their own view), with how many licenses it
    applies to now (0: the FCC record changed)."""
    used = dict(
        License.objects.filter(raw_key__in=AddressOverride.objects.values("raw_key"))
        .values_list("raw_key")
        .annotate(n=Count("usi"))
    )
    out = []
    fixes = AddressOverride.objects.exclude(action=AddressOverride.Action.IGNORE)
    for o in fixes.select_related("created_by").order_by("-updated_at"):
        o.used = used.get(o.raw_key, 0)
        out.append(o)
    return out
