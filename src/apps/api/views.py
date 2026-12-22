"""The read-only API (FR-123): storm reports, and nets with their rosters and logs, for
scripts and other systems (a county EOC's dispatch system, a spreadsheet, ARES reporting).

Every call carries a person's key (``Authorization: Bearer sss_…``, or ``?key=`` when
Config → API allows it) and reads as that person: storm reports with contacts, dispositions
and (where they may see them) injuries / fatalities for those who may open the Report log,
the public details otherwise; nets for any approved member. Times are in the key owner's
time zone (their profile's, else the site's), as ISO 8601 with the offset.
"""

import csv
import io
import json
from datetime import datetime, time, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from . import config, keys, throttle

MAX_ROWS = 10000
NET_DAYS = 30


def _error(status, message, headers=None):
    response = JsonResponse({"error": message}, status=status)
    for name, value in (headers or {}).items():
        response[name] = value
    response["Cache-Control"] = "no-store"
    return response


def _key_text(request, cfg):
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    if cfg["key_in_url"]:
        return request.GET.get("key", "").strip()
    return ""


def api(scope=None):
    """Checks the key, its scope and the rate limits; the view gets request.api_key and
    request.api_user (the key's owner), never the browser's session."""

    def wrap(view):
        @wraps(view)
        @require_GET
        def inner(request, *args, **kwargs):
            from apps.core import limits

            cfg = config.get()
            if cfg["mode"] == "off":
                return _error(404, "The API is turned off on this site.")
            try:
                key = keys.check(_key_text(request, cfg), scope)
            except keys.ApiKeyProblem as exc:
                return _error(exc.status, str(exc))
            allowed, headers = throttle.check(key, cfg)
            if not allowed:
                limits.site_hit("api", key.user)
                return _error(429, "Too many requests for this key; see Retry-After.", headers)
            request.api_key, request.api_user = key, key.user
            response = view(request, *args, **kwargs)
            for name, value in headers.items():
                response[name] = value
            response["Cache-Control"] = "no-store"
            return response

        return inner

    return wrap


def _zone(user):
    from apps.reports.config import user_time_zone

    return user_time_zone(user)


def _iso(value, zone):
    if not value:
        return None
    return value.astimezone(ZoneInfo(zone)).isoformat(timespec="seconds")


def _since(text, zone):
    """An ISO 8601 time (a date-time without an offset is in the key owner's zone)."""
    try:
        value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if timezone.is_naive(value):
        value = value.replace(tzinfo=ZoneInfo(zone))
    return value


def _download(body, kind, name):
    response = HttpResponse(body, content_type=kind)
    response["Content-Disposition"] = f'inline; filename="{name}"'
    return response


# --- index ------------------------------------------------------------------------------------


@api()
def index(request):
    """What this key is and what it may read: a quick check that a key works."""
    key, cfg = request.api_key, config.get()
    base = request.build_absolute_uri(reverse("api-index"))
    return JsonResponse(
        {
            "key": {
                "name": key.name,
                "prefix": key.prefix,
                "scopes": key.scopes,
                "expires_at": _iso(key.expires_at, _zone(request.api_user)),
            },
            "user": request.api_user.username,
            "time_zone": _zone(request.api_user),
            "limits": {"per_minute": cfg["per_minute"], "per_day": cfg["per_day"] or None},
            "endpoints": {
                "reports": base + "reports",
                "nets": base + "nets",
            },
            "docs": request.build_absolute_uri(reverse("api-docs")),
        }  # fmt: skip
    )


# --- storm reports ----------------------------------------------------------------------------

# Fields for people who can't open the Report log: what an approved member sees on the map.
PUBLIC_FIELDS = (
    "id", "number", "hazard", "magnitude", "unit", "category", "what", "notes", "location",
    "lat", "lon", "approximate", "reporter", "callsign", "trained", "source", "status", "net",
    "alert", "test",
)  # fmt: skip
DROPPED = ("observed_utc", "observed_local", "status_label", "status_at")


def _report_json(report, row, zone, full):
    out = {k: v for k, v in row.items() if k not in DROPPED}
    if not full:
        out = {k: v for k, v in out.items() if k in PUBLIC_FIELDS}
    out["observed_at"] = _iso(report.observed_at, zone)
    out["received_at"] = _iso(report.created_at, zone)
    if full:
        decided = report.rejected_at or report.net_at
        out["status_at"] = _iso(decided, zone)
    return out


def _report_rows(request, f, full):
    from apps.accounts.sharing import Viewer
    from apps.reports import access, log

    user = request.api_user
    zone = _zone(user)
    viewer = Viewer(user)
    cas = full and access.can_see_casualties(user)
    out = []
    for report in log.reports(f).iterator(chunk_size=500):
        row = log.row(report, zone, viewer, cas)
        if not full:
            who = access.reporter(report, privileged=False, viewer=viewer)
            row["reporter"], row["callsign"] = who["name"], who["callsign"]
        out.append((report, row))
        if len(out) > MAX_ROWS:
            break
    return out, cas


def _report_filter(request, full):
    from apps.reports import log

    zone = _zone(request.api_user)
    f = log.LogFilter.from_query(request.GET, zone)
    if not full and f.status in ("rejected", "all"):
        f.status = ""  # rejected reports are only in the Report log
    if request.GET.get("since"):
        since = _since(request.GET["since"], zone)
        if since is None:
            return None, "since is an ISO 8601 time, e.g. 2026-12-20T14:00:00-06:00"
        f.since = max(since, timezone.now() - timedelta(days=log.MAX_DAYS))
    return f, ""


@api("reports")
def reports(request, fmt="json"):
    """Spotter storm reports (not rejected, unless ?status=rejected or all and the key's
    owner may open the Report log). ?from=&to= local dates (default the last 7 days, at
    most a year), or ?since= an ISO time (received since then), ?hazard=, ?status=,
    ?tests=1. Newest first, at most 10,000."""
    from apps.reports import access, log

    if fmt not in ("json", "csv", "geojson"):
        return _error(404, "Formats: reports (JSON), reports.csv, reports.geojson.")
    full = access.can_see_log(request.api_user)
    f, problem = _report_filter(request, full)
    if problem:
        return _error(400, problem)
    rows, cas = _report_rows(request, f, full)
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    zone = _zone(request.api_user)
    if fmt == "csv":
        only = None if full else PUBLIC_FIELDS + ("observed_utc", "observed_local")
        body = log.to_csv([r for _, r in rows], cas, only=only)
        return _download(body, "text/csv; charset=utf-8", "storm-reports.csv")
    if fmt == "geojson":
        data = log.to_geojson([r for _, r in rows], cas)
        if not full:
            for feature in data["features"]:
                feature["properties"] = {
                    k: v for k, v in feature["properties"].items() if k in PUBLIC_FIELDS
                }
        return _download(json.dumps(data), "application/geo+json", "storm-reports.geojson")
    return JsonResponse(
        {
            "time_zone": zone,
            "from": None if f.since else f.start_date.isoformat(),
            "to": None if f.since else f.end_date.isoformat(),
            "since": _iso(f.since, zone),
            "count": len(rows),
            "truncated": truncated,
            "reports": [_report_json(rep, row, zone, full) for rep, row in rows],
        }
    )


@api("reports")
def report(request, public_id):
    from apps.reports import access, log

    full = access.can_see_log(request.api_user)
    f = log.LogFilter(
        start=None, end=None, start_date=None, end_date=None, status="all" if full else "",
        tests=True, since=datetime(2000, 1, 1, tzinfo=ZoneInfo("UTC")),
    )  # fmt: skip
    found = log.reports(f).filter(public_id=public_id).first()
    if found is None:
        return _error(404, "No such storm report.")
    zone = _zone(request.api_user)
    from apps.accounts.sharing import Viewer

    viewer = Viewer(request.api_user)
    row = log.row(found, zone, viewer, full and access.can_see_casualties(request.api_user))
    if not full:
        who = access.reporter(found, privileged=False, viewer=viewer)
        row["reporter"], row["callsign"] = who["name"], who["callsign"]
    return JsonResponse(_report_json(found, row, zone, full))


# --- nets -------------------------------------------------------------------------------------


def _net_summary(net, zone):
    return {
        "id": net.pk,
        "name": net.name,
        "service": net.service,
        "type": net.net_type.label if net.net_type_id else "",
        "organization": str(net.organization) if net.organization_id else "",
        "status": net.status,
        "activated_at": _iso(net.activated_at, zone),
        "secured_at": _iso(net.secured_at, zone),
        "frequency": net.frequency_label,
        "repeaters": [
            {"callsign": r.callsign, "frequency": f"{r.frequency_mhz:.4f}", "summary": r.summary}
            for r in net.repeaters.all()
        ],
        "offices": [o.pk for o in net.offices.all()],
    }


def _nets_allowed(user):
    from apps.nets import access

    return access.can_view(user)


@api("nets")
def nets(request):
    """Nets activated in ?from=&to= (local dates, default the last 30 days, at most a year),
    or ?status=open for the ones open now. Newest first."""
    from apps.nets.models import Net

    user = request.api_user
    if not _nets_allowed(user):
        return _error(403, "This API key's account can't see nets.")
    zone = _zone(user)
    tz = ZoneInfo(zone)
    rows = Net.objects.select_related("net_type", "organization").prefetch_related(
        "repeaters", "offices"
    )
    if request.GET.get("status") == "open":
        rows = rows.filter(status__in=Net.OPEN)
        start = end = None
    else:
        today = timezone.now().astimezone(tz).date()

        def day(name, default):
            try:
                return datetime.strptime(request.GET.get(name, ""), "%Y-%m-%d").date()
            except ValueError:
                return default

        end = day("to", today)
        start = day("from", end - timedelta(days=NET_DAYS - 1))
        if start > end:
            start, end = end, start
        start = max(start, end - timedelta(days=365))
        rows = rows.filter(
            activated_at__gte=datetime.combine(start, time.min, tz),
            activated_at__lt=datetime.combine(end + timedelta(days=1), time.min, tz),
        )
    rows = list(rows.order_by("-activated_at")[:1000])
    counts = _station_counts([n.pk for n in rows])
    out = []
    for n in rows:
        item = _net_summary(n, zone)
        item["check_ins"], item["stations"] = counts.get(n.pk, (0, 0))
        item["url"] = request.build_absolute_uri(reverse("api-net", args=[n.pk]))
        out.append(item)
    return JsonResponse(
        {
            "time_zone": zone,
            "from": start.isoformat() if start else None,
            "to": end.isoformat() if end else None,
            "count": len(out),
            "nets": out,
        }
    )


def _station_counts(ids):
    """{net id: (check-ins, different stations)}: a callsign, or a name on a chat net."""
    from django.db.models import Count, Value
    from django.db.models.functions import Coalesce, NullIf, Upper

    from apps.nets.models import Station

    station = Coalesce(NullIf(Upper("callsign"), Value("")), Upper("name"))
    rows = (
        Station.objects.filter(net_id__in=ids)
        .values("net_id")
        .annotate(n=Count("pk"), people=Count(station, distinct=True))
    )
    return {r["net_id"]: (r["n"], r["people"]) for r in rows}


def _net_data(request, pk):
    from apps.nets import aar
    from apps.nets.models import Net

    net = get_object_or_404(Net.objects.select_related("organization", "net_type"), pk=pk)
    return net, aar.build(net, request.api_user)


def _station_json(st, zone):
    return {
        "callsign": st.callsign,
        "name": st.name,
        "kind": st.kind_label,
        "location": st.location_text,
        "checked_in_at": _iso(st.checked_in_at, zone),
        "checked_out_at": _iso(st.checked_out_at, zone),
        "duration": st.duration,
        "online": st.online,
    }


def _log_json(e, zone):
    return {
        "at": _iso(e.at, zone),
        "kind": e.kind,
        "kind_label": e.get_kind_display(),
        "station": e.station_callsign,
        "to": e.to_station,
        "text": e.text,
        "place": e.location_text,
        "report": str(e.report.public_id) if e.report_id and e.report else None,
        "by": (e.created_by.get_full_name() or e.created_by.username) if e.created_by else "",
    }


@api("nets")
def net(request, pk):
    """One net: its details, NCS shifts, roster, storm reports with their dispositions, and
    the full log. Injuries / fatalities only for those who may see them."""
    user = request.api_user
    if not _nets_allowed(user):
        return _error(403, "This API key's account can't see nets.")
    net_, data = _net_data(request, pk)
    zone = _zone(user)
    reports = []
    for r in data["reports"]:
        row, item = r["row"], r["item"]
        entry = {
            "id": item["id"],
            "hazard": item["hazard_label"],
            "what": item["label"],
            "place": item["place"],
            "lat": item["lat"],
            "lon": item["lon"],
            "observed_at": _iso(row.report.observed_at, zone),
            "callsign": item["callsign"],
            "disposition": row.state,
            "reason": row.reason.label if row.reason_id else "",
            "note": row.disposition_note,
            "disposition_at": _iso(row.disposition_at, zone),
            "disposition_by": row.disposition_by.callsign if row.disposition_by_id else "",
        }
        if data["casualties_ok"]:
            cas = r["casualties"]
            entry["injuries"] = cas.injuries if cas else 0
            entry["fatalities"] = cas.fatalities if cas else 0
        reports.append(entry)
    return JsonResponse(
        {
            "time_zone": zone,
            **_net_summary(net_, zone),
            "duration": data["duration"],
            "ncs": [
                {
                    "callsign": s.callsign,
                    "started_at": _iso(s.started_at, zone),
                    "ended_at": _iso(s.ended_at, zone),
                    "duration": s.duration,
                }
                for s in data["shifts"]
            ],  # fmt: skip
            "station_count": data["station_count"],
            "roster": [_station_json(st, zone) for st in data["stations"]],
            "reports": reports,
            "report_counts": data["report_counts"],
            "log": [_log_json(e, zone) for e in data["log"]],
        }
    )


@api("nets")
def net_roster_csv(request, pk):
    user = request.api_user
    if not _nets_allowed(user):
        return _error(403, "This API key's account can't see nets.")
    net_, data = _net_data(request, pk)
    zone = _zone(user)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["callsign", "name", "kind", "location", "checked in", "checked out",
                "duration", "online"])  # fmt: skip
    from apps.reports.log import safe_cell

    for st in data["stations"]:
        row = _station_json(st, zone)
        w.writerow([safe_cell(row[k]) for k in ("callsign", "name", "kind", "location",
                    "checked_in_at", "checked_out_at", "duration", "online")])  # fmt: skip
    from apps.nets import aar

    return _download(
        "﻿" + out.getvalue(), "text/csv; charset=utf-8", aar.filename(net_, "roster.csv")
    )


@api("nets")
def net_log_csv(request, pk):
    from apps.nets import aar

    if not _nets_allowed(request.api_user):
        return _error(403, "This API key's account can't see nets.")
    net_, data = _net_data(request, pk)
    return _download(aar.to_csv(data), "text/csv; charset=utf-8", aar.filename(net_, "log.csv"))
