"""Text products pushed by NWWS-OI (owner request 2026-12-26: whatever NWWS-OI can carry, it
should).

Besides the short-duration warnings (nwws.py) and SPC's Mesoscale Discussions (spc.py), the
nwws service takes these as they're issued, within seconds:
- the selected offices' Local Storm Reports (LSR), Hazardous Weather Outlooks (HWO), Free
  Text Messages (FTM) and Public Information Statements (PNS);
- the National Water Center's Area Hydrologic Discussions (AHDNWC).
Each is stored as a TextProduct with an "nwws:" id and handed on exactly as a polled one is
(LSR reports to the storm report relay, HWO/FTM/PNS ticked on the alerts stream to Slack).

api.weather.gov keeps polling as the backstop: every BACKSTOP_SECONDS while NWWS-OI is
connected, at the usual interval while it isn't. The two copies of one product are twins
(same type and office, issued within TWIN_WINDOW): whichever arrives second is skipped, and
the poll doesn't even fetch a product NWWS-OI has already given.
"""

import logging
from datetime import UTC, datetime, timedelta

import redis
from django.conf import settings
from django.utils import timezone

from .models import Office, TextProduct

logger = logging.getLogger(__name__)

OFFICE_TYPES = {"LSR", "HWO", "FTM", "PNS"}
AHD_AWIPS = "AHDNWC"
TWIN_WINDOW = timedelta(minutes=2)
FRESH_SECONDS = 180  # the nwws service refreshes its status every minute while connected
BACKSTOP_SECONDS = {"lsr": 600, "text": 3600, "md": 600}


def taken(awips, selected):
    """Whether the nwws service stores this product (selected: the selected CWA codes)."""
    return awips == AHD_AWIPS or (awips[:3] in OFFICE_TYPES and awips[3:] in selected)


def connected(now=None):
    """True while the nwws service is connected and products are arriving."""
    from apps.core import status

    feed = status.feeds().get("nwws") or {}
    if not feed.get("ok") or not str(feed.get("detail", "")).startswith("Connected"):
        return False
    try:
        at = datetime.fromisoformat(feed["at"])
    except (KeyError, TypeError, ValueError):
        return False
    return ((now or datetime.now(UTC)) - at).total_seconds() < FRESH_SECONDS


def poll_due(name, now=None):
    """Whether a backstop poll ("lsr", "text", "md") should run: always while NWWS-OI is
    down, every BACKSTOP_SECONDS[name] while it's pushing."""
    if not connected(now):
        return True
    try:
        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3)
        return bool(client.set(f"sss:nwws:backstop:{name}", "1", nx=True,
                               ex=BACKSTOP_SECONDS[name]))  # fmt: skip
    except redis.RedisError:
        return True


def twin(product_type, office, issued_at):
    """A stored product this one is the other copy of, or None."""
    if issued_at is None:
        return None
    return TextProduct.objects.filter(
        product_type=product_type,
        office=office,
        issued_at__gte=issued_at - TWIN_WINDOW,
        issued_at__lte=issued_at + TWIN_WINDOW,
    ).first()


def store(text, meta, now=None):
    """Store one pushed product: ("lsr", report changes), ("text", product), ("ahd",
    product), or (None, None) when it isn't taken or is already stored."""
    from . import lsr, outlooks
    from .nwws import _parse_issue, normalize

    now = now or timezone.now()
    awips = (meta.get("awipsid") or "").upper()
    issued = _parse_issue(meta.get("issue")) or now
    text = normalize(text)
    product_id = f"nwws:{meta.get('id') or awips + issued.strftime('%Y%m%d%H%M')}"[:100]
    if awips == AHD_AWIPS:
        product_type, office = "AHD", None
    else:
        product_type = awips[:3]
        office = Office.objects.filter(code=awips[3:], is_selected=True).first()
        if product_type not in OFFICE_TYPES or office is None:
            return None, None
    if TextProduct.objects.filter(product_id=product_id).exists() or twin(
        product_type, office, issued
    ):
        return None, None  # the poll got it first (or NWWS-OI sent it twice)
    product = TextProduct.objects.create(
        product_id=product_id,
        product_type=product_type,
        office=office,
        attn_offices=outlooks.attn_offices(text) if office is None else [],
        issued_at=issued,
        product_text=text,
        received_at=now,
    )
    if product_type == "LSR":
        return "lsr", lsr.store_lsr_product(product, now)
    return ("ahd" if office is None else "text"), product
