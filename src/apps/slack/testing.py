"""Test messages: send a sample of any Slack message type, marked TEST MESSAGE ONLY.

Each test builds the *real* message for that type (same blocks, map, radar, temperatures,
links), from synthetic content or the latest real product, then marks it as a test and
sends it to the stream that type normally uses. Nothing is stored except a slack_post log
row with action='test'; no Alert / LSR / report / SPC rows are created.
"""

import contextvars
import logging
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.conf import settings
from django.contrib.gis.db.models import Union
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.utils import timezone

from apps.alerts import lsr as lsr_mod
from apps.alerts.models import (
    Alert,
    AlertVersion,
    EventType,
    LocalStormReport,
    Office,
    SpcProduct,
    TextProduct,
    Zone,
)
from apps.alerts.nws import NWSClient, NWSError, NWSNotConfigured
from apps.alerts.offices import to_multipolygon

from . import blocks as msg
from . import maps, relay
from .decide import Action
from .delivery import DeliveryError
from .models import RelayStream

logger = logging.getLogger(__name__)

CATEGORIES = {
    "alert": ("NWS watch / warning / advisory / statement", RelayStream.Code.ALERTS),
    "text": ("NWS text product (HWO / FTM / PNS)", RelayStream.Code.ALERTS),
    "lsr": ("Local Storm Report", RelayStream.Code.LSR),
    "spotter": ("Unconfirmed spotter report", RelayStream.Code.SPOTTER),
    "spc": ("SPC outlook / Mesoscale Discussion", RelayStream.Code.SPC),
}
VARIANTS = {
    "new": Action.NEW,
    "updated": Action.UPDATED,
    "cancelled": Action.CANCELLED,
    "expired": Action.EXPIRED,
}
STORM_BASED = {
    "tornado warning",
    "severe thunderstorm warning",
    "flash flood warning",
    "special marine warning",
    "extreme wind warning",
    "snow squall warning",
    "dust storm warning",
}
SAMPLE_TEXT = {
    "HWO": "HAZARDOUS WEATHER OUTLOOK\n\nThis is a sample Hazardous Weather Outlook used for "
    "testing.\n\n.DAY ONE...Isolated thunderstorms possible this afternoon.\n\n.DAYS TWO "
    "THROUGH SEVEN...No hazardous weather is expected.\n\n.SPOTTER INFORMATION STATEMENT..."
    "Spotter activation is not expected.",
    "FTM": "Message Date:  (test)\n\nK{office} RADAR IS DOWN FOR SCHEDULED MAINTENANCE. "
    "THIS IS A SAMPLE MESSAGE USED FOR TESTING.",
    "PNS": "PUBLIC INFORMATION STATEMENT\n\n...THIS IS A SAMPLE PUBLIC INFORMATION STATEMENT "
    "USED FOR TESTING...\n\nThe K{office} WSR-88D radar will be offline for maintenance. "
    "Use adjacent radars during the outage.",
}


class TestError(Exception):
    """A test can't be built (e.g. no CWA selected, nothing of that kind available)."""


@dataclass
class TestMessage:
    text: str
    blocks: list
    png: bytes | None
    what: str  # "Tornado Warning", "Local Storm Report", ...
    image_url: str | None = None  # direct public image (SPC MD graphic in webhook mode)
    alert: bool = False  # an NWS alert map (by URL while the card layout is on)


# --- context --------------------------------------------------------------------------------


# The CWA a test is built for (Config → Slack Streams → Test messages); default: primary.
_office_choice = contextvars.ContextVar("test_office", default=None)


def _primary_office():
    offices = Office.objects.filter(is_selected=True)
    chosen = _office_choice.get()
    office = (offices.filter(code=chosen).first() if chosen else None) or offices.order_by(
        "-is_primary", "code"
    ).first()
    if office is None:
        raise TestError("Select a CWA first (Config → CWAs).")
    return office


def _office_area(office):
    """The office's boundary, or the union of its zone shapes, or None."""
    if office.boundary is not None:
        return office.boundary
    merged = Zone.objects.filter(cwa=office.code, geom__isnull=False).aggregate(u=Union("geom"))
    return to_multipolygon(merged["u"])


def _storm_polygon(center, size=0.25):
    x, y = center.x, center.y
    ring = (
        (x - size, y - size * 0.6),
        (x + size * 0.9, y - size * 0.3),
        (x + size, y + size * 0.6),
        (x - size * 0.8, y + size * 0.5),
        (x - size, y - size * 0.6),
    )
    return MultiPolygon(Polygon(ring), srid=4326)


# --- builders -------------------------------------------------------------------------------


def _test_report_url(event_type):
    """FR-45 link on a test alert: reports filed from it are marked as test reports."""
    stream = RelayStream.objects.filter(code=RelayStream.Code.ALERTS).first()
    if stream is None or not stream.include_report_link:
        return None
    return f"{settings.PUBLIC_BASE_URL}/report/?test={event_type.pk}"


def build_alert_test(event_type, variant="new", now=None):
    now = now or timezone.now()
    office = _primary_office()
    area = _office_area(office)
    if area is None:
        raise TestError(
            f"No map area for {office.code} yet (its zone shapes load on the first ingest)."
        )
    action = VARIANTS.get(variant, Action.NEW)
    storm_based = event_type.name.lower() in STORM_BASED
    geom = _storm_polygon(area.point_on_surface) if storm_based else area
    zones = list(
        Zone.objects.filter(cwa=office.code, zone_type=Zone.ZoneType.FORECAST).values_list(
            "ugc", flat=True
        )[:12]
    )
    status = {
        Action.CANCELLED: Alert.Status.CANCELLED,
        Action.EXPIRED: Alert.Status.EXPIRED,
    }.get(action, Alert.Status.ACTIVE)
    alert = Alert(
        id=0,
        event_key=f"TEST.{event_type.name}",
        office_id=office.code,
        event_type=event_type,
        status=status,
        headline=f"{event_type.name} (test) for {office.name}",
        area_desc=f"Test area — {office.name}",
        geom=geom,
        first_sent_at=now,
        last_sent_at=now,
        expires_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=1),
    )
    version = AlertVersion(
        alert=alert,
        sent_at=now,
        cap_id="urn:oid:test",
        message_type="Update" if action != Action.NEW else "Alert",
        severity="Severe",
        urgency="Immediate",
        headline=f"THIS IS A TEST {event_type.name.upper()} FOR {office.name.upper()}",
        description="This is a test message. No hazard is occurring.",
        affected_zones=zones,
        raw={"geometry": {"type": "Polygon"} if storm_based else None, "properties": {}},
    )
    radar = relay._radar_layer(alert, storm_based)
    temperatures = relay._city_temperatures(alert, version)
    png = maps.render_alert_png(
        geom, event_type.name, storm_based, event_type.color_hex, radar=radar, temps=temperatures,
        placefiles=relay._slack_placefiles(),
    )  # fmt: skip
    text, blocks_ = msg.alert_message(
        alert, version, action, None, nws_url=relay._nws_hazards_url(alert),
        temperatures=temperatures, report_url=_test_report_url(event_type),
        source="📡 Via NWWS-OI, 4 s after issue (sample line)",
    )  # fmt: skip
    return TestMessage(text, blocks_, png, event_type.name, alert=True)


def _latest_text_product(product_type, office):
    stored = (
        TextProduct.objects.filter(product_type=product_type, office=office)
        .order_by("-issued_at")
        .first()
    )
    if stored:
        return stored
    try:
        client = NWSClient()
        items = client.get_json(f"/products/types/{product_type}/locations/{office.code}").get(
            "@graph", []
        )
        if items:
            newest = max(items, key=lambda i: i["issuanceTime"])
            data = client.get_json(f"/products/{newest['id']}")
            return TextProduct(
                product_id=data["id"],
                product_type=product_type,
                office=office,
                issued_at=timezone.now(),
                product_text=data.get("productText") or "",
                received_at=timezone.now(),
            )
    except (NWSError, NWSNotConfigured):
        logger.info("No live %s for %s", product_type, office.code)
    return None


def build_text_test(product_type, now=None):
    now = now or timezone.now()
    if product_type not in lsr_mod.TEXT_PRODUCT_TYPES:
        raise TestError(f"Unknown text product {product_type!r}.")
    office = _primary_office()
    product = _latest_text_product(product_type, office)
    if product is None:
        product = TextProduct(
            product_id="test",
            product_type=product_type,
            office=office,
            issued_at=now,
            product_text=SAMPLE_TEXT[product_type].format(office=office.code),
            received_at=now,
        )
    text, blocks_ = msg.text_product_message(product)
    return TestMessage(text, blocks_, None, lsr_mod.TEXT_PRODUCT_TYPES[product_type])


def build_lsr_test(corrected=False, now=None):
    now = now or timezone.now()
    office = _primary_office()
    area = _office_area(office)
    point = area.point_on_surface if area is not None else Point(-86.8, 33.5, srid=4326)
    report = LocalStormReport(
        office_id=office.code,
        event_at=now - timedelta(minutes=12),
        event_type="HAIL",
        magnitude=Decimal("1.75"),
        magnitude_units="INCH",
        magnitude_qualifier="E",
        location="2 N TEST LOCATION",
        county="TEST COUNTY",
        state=(office.states or ["AL"])[0],
        source="Trained Spotter",
        remarks="Golf ball size hail. This is a test report.",
        geom=point,
        report_key="test",
        received_at=now,
    )
    png = maps.render_point_png(point)
    text, blocks_ = msg.lsr_message(report, corrected=corrected)
    return TestMessage(text, blocks_, png, "Local Storm Report")


def build_spotter_test(now=None):
    now = now or timezone.now()
    office = _primary_office()
    area = _office_area(office)
    point = area.point_on_surface if area is not None else Point(-86.8, 33.5, srid=4326)
    report = SimpleNamespace(
        hazard=SimpleNamespace(label="Hail", magnitude_unit="in"),
        magnitude=Decimal("1.00"),
        location=point,
        location_text="Test location near the CWA centre",
        observed_at=now - timedelta(minutes=5),
        reporter_callsign="N0CALL",
        reporter_name="Test Spotter",
        notes="Quarter-size hail, moving northeast. This is a test report.",
    )
    from apps.reports import icons
    from apps.reports.models import hazard_color

    png = maps.render_point_png(point, color=hazard_color("hail"), icon=icons.choose(["hail"]))
    text, blocks_ = msg.spotter_report_message(report)
    return TestMessage(text, blocks_, png, "spotter report")


def build_spc_test(kind, now=None):
    if kind not in SpcProduct.Kind.values:
        raise TestError(f"Unknown SPC product {kind!r}.")
    product = SpcProduct.objects.filter(kind=kind).order_by("-issued_at").first()
    label = SpcProduct.Kind(kind).label
    if product is None:
        raise TestError(f"No {label} has been fetched yet; SPC products load every few minutes.")
    selected = list(Office.objects.filter(is_selected=True).order_by("code"))
    offices = ", ".join(o.code for o in selected) or "your CWAs"
    if kind == SpcProduct.Kind.MD:
        text, blocks_ = msg.spc_md_message(product)
        site = product.source_url.rsplit("/products/", 1)[0]
        url = f"{site}/products/md/mcd{product.md_number:04d}.png"
        return TestMessage(text, blocks_, None, label, image_url=url)
    boundaries = [o.boundary for o in selected if o.boundary is not None]
    png = maps.render_outlook_png(product, boundaries)
    relevant = bool(product.overlap_offices)
    text, blocks_ = msg.spc_outlook_message(product, relevant, offices)
    return TestMessage(text, blocks_, png, label)


def build(category, options):
    if category == "alert":
        event_type = EventType.objects.filter(id=options.get("event_type")).first()
        if event_type is None:
            raise TestError("Choose an event type.")
        return build_alert_test(event_type, options.get("variant", "new"))
    if category == "text":
        return build_text_test(options.get("product_type", "HWO"))
    if category == "lsr":
        return build_lsr_test(corrected=bool(options.get("corrected")))
    if category == "spotter":
        return build_spotter_test()
    if category == "spc":
        return build_spc_test(options.get("spc_kind", "D1"))
    raise TestError(f"Unknown test category {category!r}.")


# --- sending --------------------------------------------------------------------------------


def _with_image(blocks_, image):
    """Insert the image block just before the trailing context/links block(s)."""
    if not image:
        return blocks_
    image_blocks = msg._image_block(image, "Test map")
    if any(b.get("type") == msg.cards.COLOR_BLOCK for b in blocks_):
        # A card: the map goes right under its title, above Slack's "Show more".
        first = next(i for i, b in enumerate(blocks_) if b.get("type") == "header")
        return [*blocks_[: first + 1], *image_blocks, *blocks_[first + 1 :]]
    tail = len(blocks_)
    while tail > 0 and blocks_[tail - 1].get("type") == "context":
        tail -= 1
    return [*blocks_[:tail], *image_blocks, *blocks_[tail:]]


def send_test_message(category, options, sent_by, stream_code=None, now=None, office=None):
    """Build and send a test message, for the given CWA (default: the primary), to the
    channel a real one would go to. Returns (ok, detail)."""
    now = now or timezone.now()
    default_stream = CATEGORIES.get(category, (None, RelayStream.Code.ALERTS))[1]
    stream = RelayStream.objects.get(code=stream_code or default_stream)
    token = _office_choice.set(office or None)
    try:
        message = build(category, options)
        office_code = None if category == "spc" else _primary_office().code
    except TestError as exc:
        return False, str(exc)
    finally:
        _office_choice.reset(token)
    return _send(message, stream, office_code, sent_by, now)


def send_test_warning(alert, sent_by, now=None):
    """Post a test warning (apps.alerts.testwarn) once to the alert channel, as a marked
    test with its real map and the list of who's inside. Returns (ok, detail)."""
    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.ALERTS)
    version = alert.latest_version
    temperatures = relay._city_temperatures(alert, version)
    # A test is posted on purpose to see the whole thing: the list and its dots go in even
    # when real posts leave them out (People positions → Alert lists).
    mentions = relay._inside_mentions(alert)
    inside = relay._inside_text(alert, force=True, mentions=mentions)
    png = maps.render_alert_png(
        alert.geom, alert.event_type.name, True, alert.event_type.color_hex,
        radar=relay._radar_layer(alert, True), temps=temperatures,
        placefiles=relay._slack_placefiles(), points=relay._inside_points(alert, force=True),
    )  # fmt: skip
    text, blocks_ = msg.alert_message(
        alert, version, Action.NEW, None, temperatures=temperatures,
        report_url=_test_report_url(alert.event_type), source="🧪 Test warning made in the app",
        inside=inside or _nobody_inside(), mentions=list(mentions.values()),
        inside_table=relay._inside_table(alert, force=True) if inside else "",
    )  # fmt: skip
    message = TestMessage(text, blocks_, png, alert.event_type.name, alert=True)
    return _send(message, stream, _primary_office().code, sent_by, now)


def _nobody_inside():
    from apps.whereabouts import config as people_config

    if not people_config.get()["enabled"]:
        return ("*Inside now:* no places we know of. People positions is off (Config → Map "
                "→ People positions), so people can't be listed.")  # fmt: skip
    return "*Inside now:* no one and nothing we know of."


def _send(message, stream, office_code, sent_by, now):
    config = relay._config()
    try:
        method, transport = relay._transport(stream, config, office_code)
    except relay.NotConfigured as exc:
        relay._log(stream, config.delivery_method, "test", False, now, error=str(exc))
        return False, f"{stream.get_code_display()}: {exc}"

    try:
        if message.image_url and method == "webhook":
            image = {"image_url": message.image_url}
        elif message.image_url:
            from apps.alerts.nws import SpcClient

            path = "/products/" + message.image_url.split("/products/", 1)[1]
            png = SpcClient().get_bytes(path)
            image = relay._image(transport, method, maps.stamp_test(png), message.what)
        else:
            image = relay._image(
                transport, method, maps.stamp_test(message.png), message.what, card=message.alert
            )
        text, blocks_ = msg.mark_test(
            message.text, _with_image(message.blocks, image), message.what, sent_by
        )
        posted = relay._send(stream, method, transport, text, blocks_)
        relay._log(stream, method, "test", True, now, posted=posted)
    except (DeliveryError, NWSError, NWSNotConfigured) as exc:
        relay._log(stream, method, "test", False, now, error=str(exc))
        return False, str(exc)
    destination = transport.channel if method == "bot" else "its webhook"
    if office_code and stream.split_by_cwa:
        destination = f"{office_code}: {destination}"
    return (
        True,
        f"Test {message.what} sent to the {stream.get_code_display()} stream ({destination}).",
    )
