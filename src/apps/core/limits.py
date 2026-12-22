"""A lasting count of rate-limit hits, for Config → Status.

Two kinds:
- "upstream": an outside API answered HTTP 429 (recorded by apps.core.upstream.record);
- "site": this site turned a person away for going over one of its own limits (SITE_LIMITS).

Counted per hour in core_rate_limit_hit, so the page can say how many in the last day,
week and month and when the last one was. Recording never breaks the caller.
"""

import logging
from datetime import timedelta

from django.db import DatabaseError, connection, transaction
from django.db.models import Max, Sum
from django.utils import timezone

logger = logging.getLogger(__name__)
KEEP_DAYS = 400
SITE_LIMITS = {
    "report_locate": "Report form: location look-ups per person per minute",
    "places_lookup": "Places → Home & Work: address look-ups per person per minute",
    "report_submit": "Reports sent per person per hour",
    "api": "API requests per key (Config → API)",
}
WINDOWS = (("day", timedelta(days=1)), ("week", timedelta(days=7)), ("month", timedelta(days=30)))


def hit(side, name, detail="", now=None):
    now = now or timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO core_rate_limit_hit (hour, side, name, hits, last_at, last_detail) "
                "VALUES (%s, %s, %s, 1, %s, %s) "
                "ON CONFLICT (hour, side, name) DO UPDATE SET "
                "hits = core_rate_limit_hit.hits + 1, last_at = EXCLUDED.last_at, "
                "last_detail = EXCLUDED.last_detail",
                [hour, side, name[:120], now, (detail or "")[:200]],
            )
            cursor.execute(
                "DELETE FROM core_rate_limit_hit WHERE hour < %s",
                [hour - timedelta(days=KEEP_DAYS)],
            )
    except DatabaseError:
        logger.warning("Couldn't record a rate-limit hit (%s %s)", side, name)


def site_hit(name, user=None):
    """This site refused a request over one of its own limits."""
    hit("site", name, detail=getattr(user, "username", "") or "")


def summary(now=None):
    """[{side, name, label, day, week, month, last_at, last_detail}], every site limit and
    every API that has limited us in the last 30 days, most recent first; never-hit site
    limits last."""
    from apps.core import upstream

    from .models import RateLimitHit

    now = now or timezone.now()
    rows = {}
    for key, span in WINDOWS:
        since = (now - span).replace(minute=0, second=0, microsecond=0)
        for r in (
            RateLimitHit.objects.filter(hour__gte=since)
            .values("side", "name")
            .annotate(n=Sum("hits"), last=Max("last_at"))
        ):
            row = rows.setdefault((r["side"], r["name"]), {"day": 0, "week": 0, "month": 0})
            row[key] = r["n"]
    for name in SITE_LIMITS:
        rows.setdefault(("site", name), {"day": 0, "week": 0, "month": 0})
    out = []
    for (side, name), counts in rows.items():
        last = (
            RateLimitHit.objects.filter(side=side, name=name)
            .order_by("-last_at")
            .values("last_at", "last_detail")
            .first()
        ) or {}
        label = SITE_LIMITS.get(name, name) if side == "site" else upstream.label(name)
        out.append(
            {
                "side": side,
                "name": name,
                "label": label,
                **counts,
                "counts": [counts["day"], counts["week"], counts["month"]],
                "last_at": last.get("last_at"),
                "last_detail": last.get("last_detail", ""),
            }
        )
    epoch = now - timedelta(days=KEEP_DAYS + 1)
    out.sort(key=lambda r: (r["last_at"] or epoch, r["side"] == "upstream"), reverse=True)
    return out
