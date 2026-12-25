"""Where browsers send Content-Security-Policy reports (report-uri /csp-report/): each
distinct thing the policy blocked, or would block in report-only mode, is logged once an
hour as a warning, so it shows in Config -> Status -> Errors & warnings without flooding it.
Anyone can post here (browsers do, unsigned), so it only ever writes a short log line."""

import hashlib
import json
import logging

from django.core.cache import cache
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger("apps.core.csp")
MAX_BYTES = 16 * 1024
QUIET_SECONDS = 3600


def _field(report, *names):
    for name in names:
        value = report.get(name)
        if value:
            return str(value)[:200]
    return ""


@csrf_exempt
@require_POST
def csp_report(request):
    if len(request.body) > MAX_BYTES:
        return HttpResponse(status=413)
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return HttpResponse(status=400)
    reports = data if isinstance(data, list) else [data]
    for item in reports[:10]:
        if not isinstance(item, dict):
            continue
        report = item.get("csp-report") or item.get("body") or item
        if not isinstance(report, dict):
            continue
        directive = _field(report, "effective-directive", "effectiveDirective",
                           "violated-directive")  # fmt: skip
        blocked = _field(report, "blocked-uri", "blockedURL")
        page = _field(report, "document-uri", "documentURL").split("?")[0]
        where = _field(report, "source-file", "sourceFile").split("?")[0]
        line = _field(report, "line-number", "lineNumber")
        sample = _field(report, "script-sample", "sample")[:80]
        what = "\n".join((directive, blocked, page, where, line))
        key = "sss:csp:" + hashlib.sha256(what.encode()).hexdigest()[:24]
        if cache.add(key, 1, QUIET_SECONDS):
            logger.warning(
                "CSP %s: %s blocked on %s%s%s",
                directive or "?", blocked or "inline", page or "?",
                f" ({where}:{line})" if where else "", f" «{sample}»" if sample else "",
            )  # fmt: skip
    return HttpResponse(status=204)
