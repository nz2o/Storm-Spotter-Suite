"""Alert relay report (FR-74): what went to Slack in a date range, and how long after NWS
issued it. From the Slack post log (slack_post), one row per attempt."""

import csv
import io
import statistics
from collections import Counter, defaultdict

from apps.reports.log import safe_cell
from apps.slack.models import RelayStream, SlackPost

ACTIONS = ["new", "updated", "cancelled", "expired", "manual"]
# Latency counts automatic posts only: a manual re-post is late by design, a test isn't
# about a product at all.
TIMED = {"new", "updated", "cancelled", "expired"}
SLOWEST = 20
FAILURES = 50


def _subject(post):
    if post.alert_id:
        return post.alert.event_type.name
    if post.spc_product_id:
        return post.spc_product.get_kind_display()
    if post.text_product_id:
        return post.text_product.product_type
    if post.storm_report_id:
        return "Local storm report"
    if post.spotter_report_id:
        return "Spotter report"
    return ""


def _reference(post):
    if post.alert_id:
        return post.alert.event_key
    if post.spc_product_id:
        return post.spc_product.series_key
    if post.storm_report_id:
        return f"LSR {post.storm_report_id}"
    if post.spotter_report_id:
        return f"Report {post.spotter_report_id}"
    if post.text_product_id:
        return f"Product {post.text_product_id}"
    return ""


def _latency(post):
    """Seconds from NWS issuance to the post, for automatic posts that say when."""
    if post.action not in TIMED or not post.succeeded or post.source_issued_at is None:
        return None
    return max(0, round((post.posted_at - post.source_issued_at).total_seconds()))


def posts(period):
    """Every attempt in the range, oldest first, tests left out."""
    query = (
        SlackPost.objects.filter(posted_at__gte=period.start, posted_at__lt=period.end)
        .exclude(action=SlackPost.Action.TEST)
        .select_related("stream", "alert__event_type", "spc_product", "text_product")
        .order_by("posted_at", "id")
    )
    out = []
    for post in query:
        out.append({
            "post": post,
            "posted": post.posted_at,
            "stream": post.stream.code,
            "stream_label": RelayStream.Code(post.stream.code).label
            if post.stream.code in RelayStream.Code.values else post.stream.code,
            "action": post.action,
            "subject": _subject(post),
            "reference": _reference(post),
            "issued": post.source_issued_at,
            "latency": _latency(post),
            "latency_text": human(_latency(post)),
            "delivery": post.delivery_method,
            "ok": post.succeeded,
            "error": post.error,
        })  # fmt: skip
    return out


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1))))
    return ordered[index]


def human(seconds):
    """A duration for people: "45 s", "12 min", "3.5 h", "2.1 days"; "—" for none."""
    if seconds is None:
        return "—"
    if seconds < 90:
        return f"{round(seconds)} s"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} min"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} days"


def timing(values, unit=1):
    """{n, median, p90, max} in the values' unit, plus *_text for people. unit: seconds
    per value (60 for minutes)."""
    out = {
        "n": len(values),
        "median": round(statistics.median(values)) if values else None,
        "p90": _percentile(values, 90),
        "max": max(values) if values else None,
    }
    for key in ("median", "p90", "max"):
        out[key + "_text"] = human(out[key] * unit if out[key] is not None else None)
    return out


def _group(rows_, key):
    groups = defaultdict(list)
    for r in rows_:
        groups[key(r)].append(r)
    out = []
    for name, items in groups.items():
        actions = Counter(r["action"] for r in items if r["ok"])
        out.append({
            "name": name,
            "label": items[0]["stream_label"] if key is _stream else name,
            "posts": len(items),
            "failed": sum(1 for r in items if not r["ok"]),
            "actions": [actions.get(a, 0) for a in ACTIONS],
            "subjects": len({r["reference"] for r in items if r["reference"]}),
            "timing": timing([r["latency"] for r in items if r["latency"] is not None]),
        })  # fmt: skip
    out.sort(key=lambda g: (-g["posts"], g["name"]))
    return out


def _stream(row):
    return row["stream"]


def summary(rows_):
    ok = [r for r in rows_ if r["ok"]]
    actions = Counter(r["action"] for r in ok)
    timed = [r for r in rows_ if r["latency"] is not None]
    return {
        "posts": len(rows_),
        "sent": len(ok),
        "failed": len(rows_) - len(ok),
        "actions": [(a, actions.get(a, 0)) for a in ACTIONS],
        "timing": timing([r["latency"] for r in timed]),
        "streams": _group(rows_, _stream),
        "events": _group([r for r in rows_ if r["post"].alert_id], lambda r: r["subject"]),
        "slowest": sorted(timed, key=lambda r: -r["latency"])[:SLOWEST],
        "failures": [r for r in reversed(rows_) if not r["ok"]][:FAILURES],
    }


CSV_FIELDS = [
    ("posted", "Posted"),
    ("stream", "Stream"),
    ("action", "Action"),
    ("subject", "What"),
    ("reference", "Reference"),
    ("issued", "NWS issued"),
    ("latency", "Seconds after issue"),
    ("delivery", "Delivery"),
    ("ok", "Sent"),
    ("error", "Error"),
]


def to_csv(rows_, period):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for _, label in CSV_FIELDS])
    for r in rows_:
        cells = []
        for key, _ in CSV_FIELDS:
            value = r[key]
            if key in ("posted", "issued"):
                value = period.local(value, "%Y-%m-%d %H:%M:%S")
            elif key == "ok":
                value = "yes" if value else "no"
            elif value is None:
                value = ""
            cells.append(safe_cell(value))
        writer.writerow(cells)
    return out.getvalue()
