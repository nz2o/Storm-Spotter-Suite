"""Relay orchestration: decide, render, deliver, and log every attempt to slack_post.

Each alert is relayed under a per-alert advisory lock, always from the alert's *current*
state (latest version), so out-of-order or rapid updates collapse into the right posts.
"""

import logging
import zlib

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.alerts.models import Alert, LocalStormReport, Office, SpcProduct, TextProduct
from apps.core.crypto import SecretUnavailable, decrypt
from apps.reports.models import hazard_color

from . import blocks as msg
from . import maps
from .decide import Action, AlertRelayContext, decide
from .delivery import DeliveryError, SlackBot, Webhook
from .models import (
    DeliveryMethod,
    RelayStream,
    RelayStreamOffice,
    SlackConfig,
    SlackPost,
    SlackThread,
)

logger = logging.getLogger(__name__)

INITIAL_ACTIONS = (Action.NEW.value, Action.MANUAL.value)
CONTENT_ACTIONS = (Action.NEW.value, Action.MANUAL.value, Action.UPDATED.value)
# A spotter report's posts taken out of Slack (a moderator hid it): logged as "cancelled".
WITHDRAWN = Action.CANCELLED.value


def _spotter_posts(stream, report):
    """A spotter report's successful posts since it was last taken out of Slack."""
    posts = SlackPost.objects.filter(stream=stream, spotter_report=report, succeeded=True)
    down = (
        posts.filter(action=WITHDRAWN).order_by("-posted_at")
        .values_list("posted_at", flat=True).first()
    )  # fmt: skip
    return posts.filter(posted_at__gt=down) if down else posts


class NotConfigured(DeliveryError):
    pass


LOCK_ALERT, LOCK_SPC_SERIES = 7301, 7302


def _int4(value):
    """Fold any integer into Postgres int4 range (two's complement of the low 32 bits)."""
    value &= 0xFFFFFFFF
    return value - 0x1_0000_0000 if value >= 0x8000_0000 else value


def advisory_lock(namespace, key):
    """Transaction-scoped advisory lock on (namespace, key).

    pg_advisory_xact_lock has (int4, int4) and (int8) forms only. Unsigned 32-bit keys such
    as zlib.crc32 values (up to 4.29e9) or large ids would be sent as bigint and match
    neither, so the key is folded into int4 and both arguments are cast explicitly.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            # CAST(), not ::int4 — with client-side binding "-2147483648::int4" parses as
            # -(2147483648::int4), which overflows.
            "SELECT pg_advisory_xact_lock(CAST(%s AS int4), CAST(%s AS int4))",
            [_int4(namespace), _int4(key)],
        )


# Indirection so tests can substitute fakes.
def make_bot(token):
    return SlackBot(token)


def make_webhook(url):
    return Webhook(url)


def _config():
    return SlackConfig.objects.get_or_create(id=1)[0]


def destination(stream, office=None):
    """(channel_id, encrypted webhook URL) for a post to this stream about this office:
    the office's own (FR-151, when the stream is split by CWA and it has one), else the
    stream's."""
    channel, webhook = stream.channel_id, stream.webhook_url_encrypted
    code = getattr(office, "code", office)
    if stream.split_by_cwa and code:
        own = RelayStreamOffice.objects.filter(stream=stream, office_id=code).first()
        if own is not None:
            channel = own.channel_id or channel
            webhook = own.webhook_url_encrypted or webhook
    return channel, webhook


def _transport(stream, config, office=None):
    """(method, transport) for a stream (and the office the post is about), or raise
    NotConfigured. A bot transport carries the channel to post in as .channel."""
    channel, webhook = destination(stream, office)
    try:
        if config.delivery_method == DeliveryMethod.BOT:
            token = decrypt(config.bot_token_encrypted)
            if not token or not channel:
                raise NotConfigured("Bot mode needs a bot token and a channel for this stream")
            bot = make_bot(token)
            bot.channel = channel
            return DeliveryMethod.BOT, bot
        url = decrypt(webhook)
        if not url:
            raise NotConfigured("Webhook mode needs a webhook URL for this stream")
        return DeliveryMethod.WEBHOOK, make_webhook(url)
    except SecretUnavailable as exc:
        raise NotConfigured(f"Stored Slack secret can't be read: {exc}") from exc


def _log(stream, method, action, succeeded, now, error="", posted=None, thread_ts="", **subject):
    return SlackPost.objects.create(
        posted_at=now,
        stream=stream,
        delivery_method=method,
        action=action,
        succeeded=succeeded,
        error=error[:2000],
        channel_id=posted.channel_id if posted else "",
        ts=posted.ts if posted else "",
        thread_ts=thread_ts,
        **subject,
    )


def _image(transport, method, png, title, card=False):
    """card: an NWS alert map, which goes by URL while the card layout is on."""
    if not png:
        return None
    if method == DeliveryMethod.BOT and not (card and _card_images_by_url()):
        file_id = transport.upload_png(png, title)
        return {"slack_file_id": file_id} if file_id else None
    return {"image_url": maps.publish_png(png)}


def _card_images_by_url():
    """Cards (Config → Slack Streams → Alert cards) carry their map inside Slack's coloured
    attachment, which shows a linked image (the site's public URL, as webhook posts use) but
    not an uploaded Slack file; so with the card layout, maps go by URL."""
    from . import cards

    return cards.get()["layout"] == "card" and bool(settings.PUBLIC_BASE_URL)


def _send(stream, method, transport, text, blocks_, thread_ts=None, reply_broadcast=False):
    if method == DeliveryMethod.BOT:
        return transport.post(transport.channel, text, blocks_, thread_ts, reply_broadcast)
    transport.post(text, blocks_)
    return None


# --- alerts --------------------------------------------------------------------------------


def _report_url(stream, alert):
    """FR-45: link from an alert post to the spotter report form for that alert."""
    if not stream.include_report_link:
        return None
    return f"{settings.PUBLIC_BASE_URL}/report/?alert={alert.pk}"


def _nws_hazards_url(alert):
    """Best effort: a missing User-Agent, API error or Redis hiccup just omits the link."""
    from apps.alerts.links import nws_hazards_url
    from apps.alerts.nws import NWSClient

    try:
        return nws_hazards_url(alert.geom, NWSClient())
    except Exception:
        logger.info("NWS hazard link unavailable for alert %s", alert.id, exc_info=True)
        return None


def _radar_layer(alert, storm_based):
    """Best effort: radar for the alert's map, or None."""
    from apps.alerts.radar import radar_layer

    try:
        return radar_layer(alert.event_type, storm_based, alert.geom)
    except Exception:
        logger.info("Radar unavailable for alert %s", alert.id, exc_info=True)
        return None


def _city_temperatures(alert, version):
    """Best effort: city temperatures for heat/cold alerts, else []."""
    from apps.alerts import temps
    from apps.alerts.nws import NWSClient

    if not temps.kind(alert.event_type):
        return []
    try:
        return temps.city_temperatures(
            alert.event_type, alert.geom, version.affected_zones, NWSClient()
        )
    except Exception:
        logger.info("City temperatures unavailable for alert %s", alert.id, exc_info=True)
        return []


def _inside_table(alert, force=False):
    """Who and what is inside, as a Markdown table for the card ("" if off or failing)."""
    from apps.whereabouts import inside

    try:
        return inside.slack_table(alert, force=force)
    except Exception:  # noqa: BLE001  the list (or nothing) stands in
        logger.exception("Couldn't tabulate who is inside alert %s", alert.pk)
        return ""


def _inside_mentions(alert):
    """{user_id: Slack ID} of members inside who asked to be @-mentioned ({} if off)."""
    from apps.whereabouts import inside

    try:
        return inside.slack_mentions(alert)
    except Exception:  # noqa: BLE001
        logger.exception("Couldn't work out mentions for alert %s", alert.pk)
        return {}


def _inside_text(alert, force=False, mentions=None):
    """Who and what is inside the alert now (owner request 2026-12-19), or "" if Config
    says not to; a failure leaves the list out rather than holding up the alert."""
    from apps.whereabouts import inside

    try:
        return inside.slack_text(alert, force=force, mentions=mentions)
    except Exception:  # noqa: BLE001  the alert goes out regardless
        logger.exception("Couldn't list who is inside alert %s", alert.pk)
        return ""


def _inside_points(alert, force=False):
    """Dots for the map: where those listed in the post are ([] if the list is off)."""
    from apps.whereabouts import inside

    try:
        return inside.slack_points(alert, force=force)
    except Exception:  # noqa: BLE001
        logger.exception("Couldn't place who is inside alert %s", alert.pk)
        return []


def _alert_context(stream, alert, version, expiring, force):
    posts = SlackPost.objects.filter(stream=stream, alert=alert, succeeded=True)
    last = posts.exclude(action="test").order_by("-posted_at").first()
    last_content = posts.filter(action__in=CONTENT_ACTIONS).order_by("-posted_at").first()
    filters = set(stream.event_types.values_list("id", flat=True))
    return AlertRelayContext(
        stream_enabled=stream.is_enabled,
        event_type_allowed=not filters or alert.event_type_id in filters,
        baseline_at=stream.baseline_at,
        alert_status=alert.status,
        version_sent_at=version.sent_at,
        content_sha256=version.content_sha256,
        posted_before=posts.filter(action__in=INITIAL_ACTIONS).exists(),
        last_posted_action=last.action if last else None,
        last_posted_sha256=(
            last_content.alert_version.content_sha256
            if last_content and last_content.alert_version_id
            else None
        ),
        expiring=expiring,
        force=force,
        twin_posted=_twin_posted(stream, alert, version),
    )


def _twin_posted(stream, alert, version):
    """Was the other feed's copy of this message (NWWS-OI / API) already posted?"""
    from apps.alerts.ingest import find_twin

    twin = find_twin(alert, version.vtec, version.sent_at, version.source)
    return bool(
        twin
        and SlackPost.objects.filter(stream=stream, alert_version=twin, succeeded=True).exists()
    )


def relay_alert(alert_id, expiring=False, force=False, refire=False, now=None, text_first=False):
    """Relay an alert's current state to the alerts stream. Returns the Action taken.

    refire=True (FR-110 "Re-post as new"): post a brand-new copy of an active alert even if
    it was posted before; later changes then edit every copy and reply on the newest.
    text_first=True (NWWS-OI option, bot delivery only): a first post goes out without
    waiting for the map, which is drawn next and edited in.
    """
    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.ALERTS)
    with transaction.atomic():
        advisory_lock(LOCK_ALERT, alert_id)
        alert = Alert.objects.select_related("event_type", "latest_version", "office").get(
            id=alert_id
        )
        version = alert.latest_version
        if version is None:
            return Action.SKIP
        if alert.office is not None and not alert.office.is_selected and not expiring:
            return Action.SKIP  # office taken off Config → CWAs: only close out old posts
        if refire:
            if not stream.is_enabled or alert.status != Alert.Status.ACTIVE:
                return Action.SKIP
            action = Action.MANUAL
        else:
            action = decide(_alert_context(stream, alert, version, expiring, force))
        if action == Action.SKIP:
            return action

        config = _config()
        if action == Action.REFRESH and config.delivery_method != DeliveryMethod.BOT:
            return Action.SKIP  # webhook posts can't be edited; the first copy stands
        subject = {"alert": alert, "alert_version": version, "source_issued_at": version.sent_at}
        try:
            method, transport = _transport(stream, config, alert.office_id)
        except NotConfigured as exc:
            _log(stream, config.delivery_method, action, False, now, error=str(exc), **subject)
            return action
        shown = action
        if action == Action.REFRESH:
            # The other feed's copy of a message already posted (NWWS-OI first, then the
            # API's fuller text): edit the post in place, as it last read. Webhook posts
            # can't be edited (checked above).
            last = (
                SlackPost.objects.filter(
                    stream=stream, alert=alert, succeeded=True, action__in=CONTENT_ACTIONS
                )
                .order_by("-posted_at")
                .first()
            )
            shown = Action.UPDATED if last and last.action == Action.UPDATED else Action.NEW

        try:
            storm_based = bool((version.raw or {}).get("geometry"))
            temperatures = _city_temperatures(alert, version)
            source = msg.source_note(alert, version)
            mentions = _inside_mentions(alert)
            inside = _inside_text(alert, mentions=mentions)
            points = _inside_points(alert) if inside else []

            def map_image():
                radar = _radar_layer(alert, storm_based)
                png = maps.render_alert_png(
                    alert.geom, alert.event_type.name, storm_based, alert.event_type.color_hex,
                    radar=radar, temps=temperatures, placefiles=_slack_placefiles(),
                    points=points,
                )  # fmt: skip
                return _image(transport, method, png, alert.event_type.name, card=True)

            def message(image):
                return msg.alert_message(
                    alert, version, shown, image, nws_url=_nws_hazards_url(alert),
                    temperatures=temperatures, report_url=_report_url(stream, alert),
                    source=source, inside=inside, mentions=list(mentions.values()),
                    inside_table=_inside_table(alert) if inside else "",
                )  # fmt: skip

            threads = list(
                SlackThread.objects.filter(stream=stream, alert=alert).order_by("-created_at")
            )
            initial = action in (Action.NEW, Action.MANUAL)
            # Only a first post is sent ahead of its map: editing an existing post without
            # one would make its map blink out until the new one is drawn.
            quick = text_first and method == DeliveryMethod.BOT and initial
            text, blocks_ = message(None if quick else map_image())

            if action == Action.REFRESH:
                if not threads:
                    return Action.SKIP
                edited, stale = _edit_copies(transport, threads, text, blocks_)
                _log(
                    stream, method, Action.UPDATED, bool(edited), now, error=stale, **subject
                )  # fmt: skip
                if edited:
                    _queue_l2_map(alert, method)
                return action

            if method == DeliveryMethod.BOT and not initial and threads:
                # Keep every copy current; reply only on the most recent one. If no copy could
                # be edited, count the action as failed (no reply) so it is retried whole.
                edited, stale = _edit_copies(transport, threads, text, blocks_)
                if not edited:
                    _log(stream, method, action, False, now, error=stale, **subject)
                    return action
                newest = threads[0]
                reply_text, reply_blocks = msg.alert_thread_reply(alert, version, action, source)
                posted = transport.post(
                    newest.channel_id, reply_text, reply_blocks, newest.ts,
                    reply_broadcast=(action == Action.CANCELLED),
                )  # fmt: skip
                _log(
                    stream, method, action, True, now, posted=posted, thread_ts=newest.ts,
                    error=stale, **subject,
                )  # fmt: skip
                _queue_l2_map(alert, method)
                return action

            posted = _send(stream, method, transport, text, blocks_)
            if method == DeliveryMethod.BOT and initial:
                SlackThread.objects.create(
                    stream=stream, alert=alert, channel_id=posted.channel_id, ts=posted.ts
                )
            _log(stream, method, action, True, now, posted=posted, **subject)
            if quick:
                _add_map(alert, stream, transport, map_image, message)
            _queue_l2_map(alert, method)
            return action
        except DeliveryError as exc:
            _log(stream, method, action, False, now, error=str(exc), **subject)
            if exc.retry_after is not None:
                raise
            return action


def _slack_placefiles():
    """Site-wide placefiles an administrator put on Slack maps (Config → Polling → Placefiles)."""
    from apps.placefiles.draw import slack_placefiles

    try:
        return slack_placefiles()
    except Exception:  # noqa: BLE001  never block a post over placefiles
        logger.warning("Placefiles for Slack maps unavailable", exc_info=True)
        return []


def _wants_l2_velocity(alert):
    from apps.alerts import temps

    return "tornado" in alert.event_type.name.lower() and temps.map_mode(alert.event_type) == "auto"


def _queue_l2_map(alert, method):
    """After a tornado alert's post or edit: redraw its map with Level II velocity in the
    background (the post itself never waits for it). Bot delivery only: it edits."""
    if method != DeliveryMethod.BOT or alert.status != Alert.Status.ACTIVE:
        return
    if not _wants_l2_velocity(alert):
        return
    from .tasks import upgrade_alert_map

    transaction.on_commit(lambda: upgrade_alert_map.apply_async((alert.id,), countdown=1))


def upgrade_alert_map(alert_id, now=None):
    """Swap a tornado alert's Slack map for one with Level II storm-relative velocity.
    Returns "done", "wait" (no Level II scan yet: try again shortly) or "skip"."""
    from apps.alerts import radar

    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.ALERTS)
    with transaction.atomic():
        advisory_lock(LOCK_ALERT, alert_id)
        alert = Alert.objects.select_related("event_type", "latest_version").get(id=alert_id)
        version = alert.latest_version
        if version is None or alert.geom is None or alert.status != Alert.Status.ACTIVE:
            return "skip"
        config = _config()
        if config.delivery_method != DeliveryMethod.BOT or not _wants_l2_velocity(alert):
            return "skip"
        threads = list(SlackThread.objects.filter(stream=stream, alert=alert))
        last = (
            SlackPost.objects.filter(
                stream=stream, alert=alert, succeeded=True, action__in=CONTENT_ACTIONS
            )
            .order_by("-posted_at")
            .first()
        )
        if not threads or last is None:
            return "skip"
        layer = radar.l2_velocity_layer(version, alert.geom, now)
        if layer is None:
            return "wait"
        try:
            method, transport = _transport(stream, config, alert.office_id)
        except NotConfigured:
            return "skip"
        storm_based = bool((version.raw or {}).get("geometry"))
        png = maps.render_alert_png(
            alert.geom, alert.event_type.name, storm_based, alert.event_type.color_hex,
            radar=layer, placefiles=_slack_placefiles(),
            points=_inside_points(alert) if alert.status == Alert.Status.ACTIVE else [],
        )  # fmt: skip
        image = _image(transport, method, png, alert.event_type.name, card=True)
        shown = Action.UPDATED if last.action == Action.UPDATED else Action.NEW
        mentions = _inside_mentions(alert)
        text, blocks_ = msg.alert_message(
            alert, version, shown, image, nws_url=_nws_hazards_url(alert),
            report_url=_report_url(stream, alert), source=msg.source_note(alert, version),
            inside=_inside_text(alert, mentions=mentions), mentions=list(mentions.values()),
            inside_table=_inside_table(alert),
        )  # fmt: skip
        edited, stale = _edit_copies(transport, threads, text, blocks_)
        if stale:
            logger.info("Level II map for alert %s: %s", alert_id, stale)
        return "done" if edited else "skip"


def _add_map(alert, stream, transport, map_image, message):
    """Text-first post: draw the map now and edit it into every copy. Best effort: the post
    is already out (and logged), so a failure here is only logged, and the next edit of the
    post (e.g. the API's copy) draws the map again."""
    try:
        image = map_image()
        if image:
            text, blocks_ = message(image)
            threads = SlackThread.objects.filter(stream=stream, alert=alert)
            _edit_copies(transport, threads, text, blocks_)
    except Exception:
        logger.warning("Adding the map to alert %s's post failed", alert.id, exc_info=True)


def _edit_copies(transport, threads, text, blocks_):
    """Edit every Slack copy. A copy that can't be edited (e.g. deleted in Slack) doesn't
    stop the others; rate limits still propagate for a retry.

    Returns (edited_count, note of failures or "").
    """
    edited, failed = 0, []
    for thread in threads:
        try:
            transport.update(thread.channel_id, thread.ts, text, blocks_)
            edited += 1
        except DeliveryError as exc:
            if exc.retry_after is not None:
                raise
            failed.append(f"copy {thread.ts}: {exc}")
    return edited, "; ".join(failed)


def retry_failed_closings(now=None, window_hours=6, backoff_minutes=10):
    """Retry EXPIRED/CANCELLED posts that failed (e.g. Slack rejected the edit).

    Closed alerts are no longer picked up by the expiry sweep, so without this a failed
    closing edit would leave the Slack post looking active. Only alerts with a failed
    closing attempt in the window are retried, at most once per backoff period each.
    Returns {alert_id: Action}.
    """
    from datetime import timedelta

    now = now or timezone.now()
    stream = RelayStream.objects.filter(code=RelayStream.Code.ALERTS).first()
    if stream is None:
        return {}
    closing = (Action.CANCELLED.value, Action.EXPIRED.value)
    failed_ids = set(
        SlackPost.objects.filter(
            stream=stream,
            action__in=closing,
            succeeded=False,
            posted_at__gte=now - timedelta(hours=window_hours),
        ).values_list("alert_id", flat=True)
    )
    results = {}
    for alert in Alert.objects.filter(id__in=failed_ids - {None}):
        posts = SlackPost.objects.filter(stream=stream, alert=alert)
        if posts.filter(action__in=closing, succeeded=True).exists():
            continue
        last = posts.order_by("-posted_at").first()
        if last and last.posted_at > now - timedelta(minutes=backoff_minutes):
            continue
        try:
            results[alert.id] = relay_alert(
                alert.id, expiring=alert.status == Alert.Status.EXPIRED, now=now
            )
        except Exception:
            logger.exception("Retrying closing post failed for alert %s", alert.id)
    return results


def refire_alerts(alert_ids=None, now=None):
    """Re-post the given active alerts (or all active ones) as new Slack messages (FR-110).

    Each alert is isolated; a summary goes to Status -> Events.
    """
    from apps.core import status

    active = Alert.objects.filter(status=Alert.Status.ACTIVE)
    if alert_ids is not None:
        active = active.filter(id__in=alert_ids)
    results = {}
    for alert in active.select_related("event_type"):
        label = f"{alert.event_type.name} ({alert.event_key})"
        try:
            results[label] = relay_alert(alert.id, refire=True, now=now)
        except Exception as exc:
            logger.exception("Re-post failed for alert %s", alert.id)
            results[label] = f"error: {exc}"
    posted = sum(1 for v in results.values() if v == Action.MANUAL)
    detail = "; ".join(f"{k}: {v}" for k, v in results.items()) or "no active alerts selected"
    try:
        status.add_event(f"Re-post as new: {posted} of {len(results)} posted. {detail}")
    except Exception:
        logger.exception("Could not record re-post summary")
    return results


def refire_spc(product_ids=None, now=None):
    """Re-post current SPC outlooks/MDs (all, or the given latest-issuance ids) as new Slack
    messages. Only products overlapping the CWAs (and above the stream's minimum) qualify.
    """
    from apps.alerts.spc import current_products
    from apps.core import status

    stream = RelayStream.objects.filter(code=RelayStream.Code.SPC).first()
    products = current_products(now)
    if product_ids is not None:
        products = [p for p in products if p.id in set(product_ids)]
    results = {}
    for product in products:
        label = f"{product.get_kind_display()} ({product.series_key})"
        try:
            outcome = relay_spc_product(product.id, refire=True, now=now)
        except Exception as exc:
            logger.exception("Re-post failed for SPC product %s", product.id)
            outcome = f"error: {exc}"
        if outcome == Action.SKIP and stream is not None:
            outcome = explain_spc(stream, product) or "skipped"
        results[label] = outcome
    posted = sum(1 for v in results.values() if v == Action.MANUAL)
    detail = "; ".join(f"{k}: {v}" for k, v in results.items()) or "nothing current selected"
    try:
        status.add_event(f"Re-post SPC as new: {posted} of {len(results)} posted. {detail}")
    except Exception:
        logger.exception("Could not record SPC re-post summary")
    return results


def history_version(alert):
    """The version of an ended alert to re-post: its last full message, not the cancellation."""
    from apps.alerts.models import AlertVersion

    return (
        alert.versions.exclude(message_type=AlertVersion.MessageType.CANCEL)
        .order_by("-sent_at")
        .first()
        or alert.latest_version
    )


def repost_from_history(alert_id, now=None):
    """Post an ended alert from the stored history (FR-110) as a new, one-off Slack message.

    It says plainly that it's from the history and when the alert ended. The map has the
    alert's area only (no radar, temperatures or placefiles: those would be today's, not the
    alert's), and no live NWS link or report link. No thread is kept: the alert is over, so
    nothing later edits or replies to it. A still-active alert is re-posted as usual.
    """
    now = now or timezone.now()
    alert = Alert.objects.select_related("event_type", "latest_version", "office").get(id=alert_id)
    if alert.status == Alert.Status.ACTIVE:
        return relay_alert(alert_id, refire=True, now=now)
    stream = RelayStream.objects.get(code=RelayStream.Code.ALERTS)
    version = history_version(alert)
    if version is None or not stream.is_enabled:
        return Action.SKIP
    config = _config()
    subject = {"alert": alert, "alert_version": version, "source_issued_at": version.sent_at}
    try:
        method, transport = _transport(stream, config, alert.office_id)
    except NotConfigured as exc:
        _log(stream, config.delivery_method, Action.MANUAL, False, now, error=str(exc), **subject)
        return f"not sent: {exc}"
    try:
        storm_based = bool((version.raw or {}).get("geometry"))
        png = maps.render_alert_png(
            alert.geom, alert.event_type.name, storm_based, alert.event_type.color_hex
        )
        image = _image(transport, method, png, alert.event_type.name, card=True)
        text, blocks_ = msg.alert_message(alert, version, Action.MANUAL, image)
        how = "was cancelled" if alert.status == Alert.Status.CANCELLED else "ended"
        ended = alert.ends_at or alert.expires_at or alert.last_sent_at
        banner = (
            f"📜 *From the alert history.* This alert {how} {msg._z(ended)}; it is not "
            "in effect. Re-posted by an administrator."
        )
        blocks_.insert(0, {"type": "section", "text": {"type": "mrkdwn", "text": banner}})
        text = "FROM HISTORY (not in effect): " + text
        posted = _send(stream, method, transport, text, blocks_)
        _log(stream, method, Action.MANUAL, True, now, posted=posted, **subject)
    except DeliveryError as exc:
        _log(stream, method, Action.MANUAL, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
        return f"not sent: {exc}"
    return Action.MANUAL


def repost_history(alert_ids, now=None):
    """Re-post the given alerts from the history; a summary goes to Status -> Events."""
    from apps.core import status

    results = {}
    for alert in Alert.objects.filter(id__in=alert_ids).select_related("event_type"):
        label = f"{alert.event_type.name} ({alert.event_key})"
        try:
            results[label] = repost_from_history(alert.id, now=now)
        except Exception as exc:
            logger.exception("History re-post failed for alert %s", alert.id)
            results[label] = f"error: {exc}"
    posted = sum(1 for v in results.values() if v == Action.MANUAL)
    detail = "; ".join(f"{k}: {v}" for k, v in results.items()) or "no alerts found"
    try:
        status.add_event(f"Re-post from history: {posted} of {len(results)} sent. {detail}")
    except Exception:
        logger.exception("Could not record history re-post summary")
    return results


def refire_everything(now=None):
    """'Re-post everything as new': every active NWS alert and every current SPC product."""
    return {"alerts": refire_alerts(now=now), "spc": refire_spc(now=now)}


def post_all_active(now=None):
    """Force an initial post for every active alert, and every current SPC outlook/MD
    overlapping the CWAs, not yet posted ("Post all active now").

    Each item is isolated: one failure doesn't stop the rest. Returns {key: Action | str}
    and records a summary (with reasons for SPC skips) on the Status page.
    """
    from apps.alerts.spc import current_products
    from apps.core import status

    results, lines = {}, []
    active = Alert.objects.filter(status=Alert.Status.ACTIVE).filter(
        Q(office__isnull=True) | Q(office__is_selected=True)
    )
    for alert_id in active.values_list("id", flat=True):
        try:
            results[f"alert:{alert_id}"] = relay_alert(alert_id, force=True, now=now)
        except Exception as exc:
            logger.exception("Post all: alert %s failed", alert_id)
            results[f"alert:{alert_id}"] = f"error: {exc}"

    spc_stream = RelayStream.objects.filter(code=RelayStream.Code.SPC).first()
    for product in current_products(now):
        key = f"spc:{product.id}"
        try:
            results[key] = relay_spc_product(product.id, force=True, now=now)
        except Exception as exc:
            logger.exception("Post all: SPC product %s failed", product.id)
            results[key] = f"error: {exc}"
        outcome = results[key]
        if outcome == Action.SKIP and spc_stream is not None:
            outcome = explain_spc(spc_stream, product) or "already posted"
        lines.append(f"{product.get_kind_display()} ({product.series_key}): {outcome}")

    posted = sum(1 for v in results.values() if v == Action.MANUAL)
    errors = sum(1 for v in results.values() if isinstance(v, str) and v.startswith("error"))
    summary = f"Post all active now: {posted} posted, {errors} error(s), {len(results)} checked."
    if lines:
        summary += " SPC — " + "; ".join(lines)
    try:
        status.add_event(summary)
    except Exception:
        logger.exception("Could not record post-all summary")
    return results


# --- LSRs ----------------------------------------------------------------------------------


def relay_storm_report(report_id, corrected=False, now=None):
    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.LSR)
    report = LocalStormReport.objects.get(id=report_id)
    if not stream.is_enabled:
        return Action.SKIP
    posts = SlackPost.objects.filter(stream=stream, storm_report=report, succeeded=True)
    root = posts.filter(action__in=INITIAL_ACTIONS).order_by("posted_at").first()
    if root is None and stream.baseline_at and report.received_at <= stream.baseline_at:
        return Action.SKIP
    action = Action.UPDATED if corrected and root else Action.NEW
    if action == Action.NEW and root:
        return Action.SKIP

    config = _config()
    subject = {"storm_report": report, "source_issued_at": report.text_product.issued_at}
    try:
        method, transport = _transport(stream, config, report.office_id)
    except NotConfigured as exc:
        _log(stream, config.delivery_method, action, False, now, error=str(exc), **subject)
        return action
    try:
        png = maps.render_point_png(report.geom)
        image = _image(transport, method, png, report.event_type)
        text, blocks_ = msg.lsr_message(report, corrected=corrected, image=image)
        if method == DeliveryMethod.BOT and root and root.ts:
            transport.update(root.channel_id, root.ts, text, blocks_)
            posted = transport.post(root.channel_id, "✏️ Corrected by NWS", None, root.ts)
            _log(stream, method, action, True, now, posted=posted, thread_ts=root.ts, **subject)
        else:
            posted = _send(stream, method, transport, text, blocks_)
            _log(stream, method, action, True, now, posted=posted, **subject)
        return action
    except DeliveryError as exc:
        _log(stream, method, action, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
        return action


# --- spotter reports (FR-4) ------------------------------------------------------------------


# Pin colours by hazard (roughly the NWS LSR map palette).
def _covering_warnings(report, now, limit=3):
    """Active warnings whose area contains the report's location (other than the one it
    was filed from). Not for test reports: a real warning on a test post would confuse."""
    if report.is_test or report.location is None:
        return []
    from apps.core.mapdata import active_alerts

    try:
        return list(
            active_alerts(now)
            .filter(vtec_significance="W", geom__contains=report.location)
            .exclude(pk=report.alert_id or 0)
            .select_related("latest_version")[:limit]
        )
    except Exception:
        logger.warning("Couldn't look up warnings for report %s", report.pk, exc_info=True)
        return []


def _photo_images(transport, method, report, now):
    """Image blocks for the report's photos (Config → Photos: post them). Bot: each photo
    is uploaded once and its Slack file reused on later redraws. Webhook: Slack fetches it
    from a signed, unlisted link on this site; those photos are marked as posted."""
    from apps.reports import photos as photo_mod
    from apps.reports.models import ReportPhoto

    images = []
    for photo in photo_mod.slack_photos(report):
        if method == DeliveryMethod.BOT:
            if not photo.slack_file_id:
                try:
                    data = photo_mod.read_bytes(photo)
                except (OSError, photo_mod.PhotoError):
                    logger.warning("Photo %s file unreadable; not posted", photo.pk)
                    continue
                file_id = transport.upload_file(
                    data, f"report-{report.pk}-photo-{photo.pk}.jpg", f"Report #{report.pk} photo"
                )
                if not file_id:
                    continue
                ReportPhoto.objects.filter(pk=photo.pk).update(slack_file_id=file_id)
                photo.slack_file_id = file_id
            images.append({"slack_file_id": photo.slack_file_id})
        else:
            images.append({"image_url": photo_mod.slack_url(photo)})
            if photo.slack_posted_at is None:
                ReportPhoto.objects.filter(pk=photo.pk).update(slack_posted_at=now)
    return images


def _report_office(report):
    """The CWA a spotter report is in (FR-151 per-CWA channels): its alert's office, else
    the selected CWA whose boundary holds its location, else None (the stream's channel)."""
    if report.alert_id and report.alert.office_id:
        return report.alert.office_id
    if report.location is None:
        return None
    return (
        Office.objects.filter(is_selected=True, boundary__contains=report.location)
        .order_by("-is_primary", "code")
        .values_list("code", flat=True)
        .first()
    )


def relay_spotter_report(report_id, now=None):
    """Post a spotter report to the spotter stream, once."""
    from apps.reports.models import SpotterReport

    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.SPOTTER)
    report = (
        SpotterReport.objects.select_related("hazard", "alert")
        .prefetch_related("observations", "photos")
        .get(id=report_id)
    )
    if not stream.is_enabled or report.moderation_status not in ("published", "approved"):
        return Action.SKIP
    if report.rejected_at is not None:
        return Action.SKIP
    if _spotter_posts(stream, report).exists():
        return Action.SKIP
    action = Action.NEW
    config = _config()
    subject = {"spotter_report": report, "source_issued_at": report.observed_at}
    try:
        method, transport = _transport(stream, config, _report_office(report))
    except NotConfigured as exc:
        _log(stream, config.delivery_method, action, False, now, error=str(exc), **subject)
        return action
    try:
        png = None
        if report.location is not None:  # a typed place nothing could find has no map
            png = maps.render_point_png(
                report.location, color=hazard_color(report.hazard_id), icon=report_icon(report)
            )
            if report.is_test:
                png = maps.stamp_test(png)
        image = _image(transport, method, png, f"{report.hazard.label} report")
        photos = _photo_images(transport, method, report, now)
        text, blocks_ = msg.spotter_report_message(
            report,
            image=image,
            covering=_covering_warnings(report, now),
            now=now,
            photos=photos,
        )
        if report.is_test:
            who = report.reporter_callsign or report.reporter_name or "a spotter"
            text, blocks_ = msg.mark_test(text, blocks_, "spotter report", who)
        posted = _send(stream, method, transport, text, blocks_)
        _log(stream, method, action, True, now, posted=posted, **subject)
        # Photos that arrived from the phone while this was being posted.
        if method == DeliveryMethod.BOT and len(_visible_photo_ids(report)) > len(photos):
            refresh_spotter_post(report_id, now=now)
        return action
    except DeliveryError as exc:
        _log(stream, method, action, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
        return action


def _visible_photo_ids(report):
    from apps.reports import photos as photo_mod

    report = type(report).objects.prefetch_related("photos").get(pk=report.pk)
    return [p.pk for p in photo_mod.slack_photos(report)]


def relay_spotter_photos(report_id, now=None):
    """The sender's phone finished uploading photos after the report was posted. Bot: the
    post is redrawn with them. Webhook (posts can't be edited): one follow-up message with
    the photos not posted yet."""
    from apps.reports import photos as photo_mod
    from apps.reports.models import SpotterReport

    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.SPOTTER)
    config = _config()
    if not stream.is_enabled:
        return Action.SKIP
    if config.delivery_method == DeliveryMethod.BOT:
        return refresh_spotter_post(report_id, now=now)
    report = (
        SpotterReport.objects.select_related("hazard")
        .prefetch_related("photos", "observations")
        .get(id=report_id)
    )
    posted_before = _spotter_posts(stream, report).filter(action__in=INITIAL_ACTIONS).exists()
    waiting = [p for p in photo_mod.slack_photos(report) if p.slack_posted_at is None]
    if not posted_before or not waiting:
        return Action.SKIP  # the first post will carry them
    subject = {"spotter_report": report, "source_issued_at": report.observed_at}
    try:
        method, transport = _transport(stream, config, _report_office(report))
    except NotConfigured as exc:
        _log(stream, config.delivery_method, Action.UPDATED, False, now, error=str(exc), **subject)
        return Action.UPDATED
    try:
        images = [{"image_url": photo_mod.slack_url(p)} for p in waiting]
        text, blocks_ = msg.spotter_report_photos_message(report, images)
        posted = _send(stream, method, transport, text, blocks_)
        from apps.reports.models import ReportPhoto

        ReportPhoto.objects.filter(pk__in=[p.pk for p in waiting]).update(slack_posted_at=now)
        _log(stream, method, Action.UPDATED, True, now, posted=posted, **subject)
        return Action.UPDATED
    except DeliveryError as exc:
        _log(stream, method, Action.UPDATED, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
        return Action.UPDATED


def delete_slack_files(file_ids):
    """Take the bot's uploads of hidden / removed photos back out of Slack."""
    config = _config()
    if config.delivery_method != DeliveryMethod.BOT or not config.bot_token_encrypted:
        return 0
    try:
        bot = make_bot(decrypt(config.bot_token_encrypted))
    except SecretUnavailable:
        return 0
    for file_id in file_ids:
        bot.delete_file(file_id)
    return len(file_ids)


def report_icon(report):
    from apps.reports import icons

    return icons.for_report(report)


def _relayed(report):
    from apps.nets.models import NetReport

    row = (
        NetReport.objects.filter(report=report, disposition="relayed")
        .select_related("disposition_by")
        .order_by("-disposition_at")
        .first()
    )
    if row is None:
        return None
    by = row.disposition_by
    return {"by": (by.callsign or by.get_full_name()) if by else "", "at": row.disposition_at}


def refresh_spotter_post(report_id, now=None):
    """Re-draw a spotter report's Slack post after net control acts on it (owner decision
    2026-12-02): relayed to NWS marks it so; undoing it puts it back. Not relayed changes
    nothing in Slack. A rejected report's post is deleted (withdraw_spotter_post, owner
    decision 2026-12-10); should one still be there, it's redrawn as a short "removed"
    notice.

    Bot mode edits the post. Webhook posts can't be edited, so a relay is announced in a
    new short message and a rejection can't be taken back out of Slack."""
    from apps.reports.models import SpotterReport

    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.SPOTTER)
    report = (
        SpotterReport.objects.select_related("hazard", "alert")
        .prefetch_related("observations", "photos")
        .get(id=report_id)
    )
    if not stream.is_enabled:
        return Action.SKIP
    root = (
        _spotter_posts(stream, report).filter(action__in=INITIAL_ACTIONS)
        .order_by("posted_at").first()
    )  # fmt: skip
    if root is None:
        return Action.SKIP
    relayed = None if report.rejected_at else _relayed(report)
    config = _config()
    subject = {"spotter_report": report, "source_issued_at": report.observed_at}
    try:
        method, transport = _transport(stream, config, _report_office(report))
    except NotConfigured as exc:
        _log(stream, config.delivery_method, Action.UPDATED, False, now, error=str(exc), **subject)
        return Action.UPDATED
    try:
        if method != DeliveryMethod.BOT or not root.ts:
            if not relayed:
                return Action.SKIP
            text, blocks_ = msg.spotter_report_message(report, relayed=relayed, now=now)
            posted = _send(stream, method, transport, text, blocks_)
            _log(stream, method, Action.UPDATED, True, now, posted=posted, **subject)
            return Action.UPDATED
        if report.rejected_at:
            text, blocks_ = msg.spotter_report_removed_message(report)
            from apps.reports import photos as photo_mod

            in_slack = report.photos.exclude(slack_file_id="")
            uploaded = list(in_slack.values_list("slack_file_id", flat=True))
            report.photos.update(slack_file_id="")
            photo_mod.forget_in_slack(uploaded)
        else:
            png = None
            if report.location is not None:
                png = maps.render_point_png(
                    report.location, color=hazard_color(report.hazard_id), icon=report_icon(report)
                )
                if report.is_test:
                    png = maps.stamp_test(png)
            image = _image(transport, method, png, f"{report.hazard.label} report")
            text, blocks_ = msg.spotter_report_message(
                report,
                image=image,
                covering=_covering_warnings(report, now),
                now=now,
                relayed=relayed,
                photos=_photo_images(transport, method, report, now),
            )
            if report.is_test:
                who = report.reporter_callsign or report.reporter_name or "a spotter"
                text, blocks_ = msg.mark_test(text, blocks_, "spotter report", who)
        transport.update(root.channel_id, root.ts, text, blocks_)
        _log(stream, method, Action.UPDATED, True, now, thread_ts=root.ts, **subject)
        return Action.UPDATED
    except DeliveryError as exc:
        _log(stream, method, Action.UPDATED, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
        return Action.UPDATED


def withdraw_spotter_post(report_id, now=None):
    """A moderator hid the report (owner decision 2026-12-08), or net control rejected it
    (2026-12-10): bot mode deletes its post,
    thread replies and photo uploads from Slack. Webhook posts can't be deleted, so they're
    left as they are."""
    from apps.reports import photos as photo_mod
    from apps.reports.models import SpotterReport

    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.SPOTTER)
    report = SpotterReport.objects.get(id=report_id)
    config = _config()
    posts = list(_spotter_posts(stream, report).exclude(ts="").exclude(action=WITHDRAWN))
    if config.delivery_method != DeliveryMethod.BOT or not posts:
        return Action.SKIP
    subject = {"spotter_report": report, "source_issued_at": report.observed_at}
    try:
        bot = make_bot(decrypt(config.bot_token_encrypted))
    except SecretUnavailable as exc:
        _log(stream, DeliveryMethod.BOT, WITHDRAWN, False, now, error=str(exc), **subject)
        return Action.SKIP
    try:
        # Replies first, then the post itself.
        for post in sorted(posts, key=lambda p: (not p.thread_ts, p.posted_at), reverse=False):
            bot.delete(post.channel_id, post.ts)
    except DeliveryError as exc:
        _log(stream, DeliveryMethod.BOT, WITHDRAWN, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
        return Action.SKIP
    in_slack = report.photos.exclude(slack_file_id="")
    uploaded = list(in_slack.values_list("slack_file_id", flat=True))
    report.photos.update(slack_file_id="", slack_posted_at=None)
    photo_mod.forget_in_slack(uploaded)
    _log(stream, DeliveryMethod.BOT, WITHDRAWN, True, now, **subject)
    return WITHDRAWN


def restore_spotter_post(report_id, now=None):
    """A moderator unhid the report, or a rejection was undone: post it again if it was
    taken out of Slack, else
    redraw the post that's there."""
    from apps.reports.models import SpotterReport

    stream = RelayStream.objects.get(code=RelayStream.Code.SPOTTER)
    report = SpotterReport.objects.get(id=report_id)
    if _spotter_posts(stream, report).filter(action__in=INITIAL_ACTIONS).exists():
        return refresh_spotter_post(report_id, now=now)
    return relay_spotter_report(report_id, now=now)


def announce_report_edit(report_id, edit_id, now=None):
    """A sender edited their report (FR-66; owner decision 2026-12-04). Bot mode: redraw the
    post (it gets an "edited" mark) and reply in its thread with what changed. Webhook mode:
    a short correction post. Nothing when only private details changed (sources' contacts,
    injuries / fatalities) or the report was never posted."""
    from apps.reports.models import ReportEdit, SpotterReport

    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.SPOTTER)
    edit = ReportEdit.objects.filter(pk=edit_id, report_id=report_id).first()
    report = SpotterReport.objects.filter(pk=report_id).first()
    if edit is None or report is None or report.rejected_at or not stream.is_enabled:
        return Action.SKIP
    if not any(c.get("public") for c in edit.changes):
        return Action.SKIP
    root = (
        _spotter_posts(stream, report).filter(action__in=INITIAL_ACTIONS)
        .order_by("posted_at").first()
    )  # fmt: skip
    if root is None:
        return Action.SKIP
    config = _config()
    subject = {"spotter_report": report, "source_issued_at": report.observed_at}
    try:
        method, transport = _transport(stream, config, _report_office(report))
    except NotConfigured as exc:
        _log(stream, config.delivery_method, Action.UPDATED, False, now, error=str(exc), **subject)
        return Action.UPDATED
    try:
        if method == DeliveryMethod.BOT and root.ts:
            refresh_spotter_post(report_id, now=now)
            text, blocks_ = msg.spotter_report_edit_message(report, edit, thread=True)
            posted = transport.post(root.channel_id, text, blocks_, root.ts, False)
            _log(stream, method, Action.UPDATED, True, now, posted=posted, thread_ts=root.ts,
                 **subject)  # fmt: skip
        else:
            text, blocks_ = msg.spotter_report_edit_message(report, edit, thread=False)
            posted = _send(stream, method, transport, text, blocks_)
            _log(stream, method, Action.UPDATED, True, now, posted=posted, **subject)
        return Action.UPDATED
    except DeliveryError as exc:
        _log(stream, method, Action.UPDATED, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
        return Action.UPDATED


# --- text products (HWO) -------------------------------------------------------------------


def relay_text_product(product_id, now=None):
    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.ALERTS)
    product = TextProduct.objects.select_related("office").get(id=product_id)
    if not stream.is_enabled or product.product_type not in stream.product_types:
        return Action.SKIP
    if stream.baseline_at and product.issued_at <= stream.baseline_at:
        return Action.SKIP
    if SlackPost.objects.filter(stream=stream, text_product=product, succeeded=True).exists():
        return Action.SKIP

    config = _config()
    subject = {"text_product": product, "source_issued_at": product.issued_at}
    try:
        method, transport = _transport(stream, config, product.office_id)
        text, blocks_ = msg.text_product_message(product)
        posted = _send(stream, method, transport, text, blocks_)
        _log(stream, method, Action.NEW, True, now, posted=posted, **subject)
    except DeliveryError as exc:
        _log(stream, config.delivery_method, Action.NEW, False, now, error=str(exc), **subject)
        if exc.retry_after is not None:
            raise
    return Action.NEW


# --- tests ---------------------------------------------------------------------------------


def send_test(stream, now=None):
    """Post a test message to a stream's destination, and (split by CWA, FR-151) to each
    CWA that has its own. Returns (ok, detail)."""
    now = now or timezone.now()
    config = _config()
    targets = [(None, "Default")]
    if stream.split_by_cwa:
        bot = config.delivery_method == DeliveryMethod.BOT
        for own in RelayStreamOffice.objects.filter(stream=stream).order_by("office_id"):
            if own.channel_id if bot else own.webhook_url_encrypted:
                targets.append((own.office_id, own.office_id))
    results = []
    for office, label in targets:
        where = f"{label}: " if len(targets) > 1 else ""
        try:
            method, transport = _transport(stream, config, office)
            text, blocks_ = msg.test_message(stream)
            posted = _send(stream, method, transport, text, blocks_)
            _log(stream, method, "test", True, now, posted=posted)
            results.append((True, f"{where}sent."))
        except DeliveryError as exc:
            _log(stream, config.delivery_method, "test", False, now, error=str(exc))
            results.append((False, f"{where}{exc}"))
    if len(results) == 1:
        ok, detail = results[0]
        return ok, "Test message sent." if ok else detail
    return all(ok for ok, _ in results), " · ".join(d for _, d in results)


# --- SPC outlooks and Mesoscale Discussions --------------------------------------------------


def _spc_relevant(stream, product):
    from apps.alerts.spc import category_rank

    if not product.overlap_offices:
        return False
    if product.kind in ("D1", "D2", "D3"):
        return category_rank(product.max_category) >= category_rank(stream.spc_min_category)
    return True


def explain_spc(stream, product):
    """Why an SPC product won't post, or "" if it qualifies (Status page, post-all summary)."""
    from apps.alerts.spc import category_rank

    if not stream.is_enabled:
        return "SPC stream is turned off"
    if product.kind not in stream.product_types:
        return f"{product.get_kind_display()} isn't ticked on the SPC stream"
    if not product.overlap_offices:
        return "doesn't overlap your CWAs"
    if product.kind in ("D1", "D2", "D3") and category_rank(product.max_category) < category_rank(
        stream.spc_min_category
    ):
        return f"{product.max_category} is below the stream's minimum ({stream.spc_min_category})"
    return ""


def _spc_image(transport, method, product, boundaries):
    """Bot: upload PNG. Webhook: SPC's own MD graphic is public; our outlook map needs
    PUBLIC_BASE_URL."""
    from apps.alerts.nws import NWSError, NWSNotConfigured, SpcClient

    if product.kind == SpcProduct.Kind.MD:
        path = f"/products/md/mcd{product.md_number:04d}.png"
        if method == DeliveryMethod.WEBHOOK:
            return {"image_url": f"{product.source_url.rsplit('/products/', 1)[0]}{path}"}
        try:
            png = SpcClient().get_bytes(path)
        except (NWSError, NWSNotConfigured):
            png = None
    else:
        png = maps.render_outlook_png(product, boundaries)
    return _image(transport, method, png, f"SPC {product.get_kind_display()}")


def relay_spc_product(product_id, force=False, refire=False, now=None):
    """Relay one SPC issuance. Each Valid period (series) is its own Slack post; a new
    Valid period never edits an older one. A re-sent/corrected product for a Valid period
    already posted edits that post and always replies in its thread ("Updated"), shown in
    the channel too when the risk over the CWAs changed.

    refire=True ("Re-post as new"): post a fresh copy even if the series was posted. Later
    issuances then edit every copy and reply on the newest.
    """
    now = now or timezone.now()
    stream = RelayStream.objects.get(code=RelayStream.Code.SPC)
    product = SpcProduct.objects.get(id=product_id)
    if not stream.is_enabled or product.kind not in stream.product_types:
        return Action.SKIP

    with transaction.atomic():
        advisory_lock(LOCK_SPC_SERIES, zlib.crc32(f"{product.kind}:{product.series_key}".encode()))
        series = SlackPost.objects.filter(
            stream=stream,
            spc_product__kind=product.kind,
            spc_product__series_key=product.series_key,
            succeeded=True,
        )
        if not refire and series.filter(spc_product=product).exists():
            return Action.SKIP
        initials = series.filter(action__in=INITIAL_ACTIONS)
        posted_before = initials.exists()
        # Editable Slack copies (bot mode), newest first; webhook posts have no ts.
        copies = list(initials.exclude(ts="").order_by("-posted_at"))
        relevant = _spc_relevant(stream, product)
        selected = list(Office.objects.filter(is_selected=True).order_by("code"))
        offices = ", ".join(o.code for o in selected) or "your CWAs"

        if refire:
            if not relevant:
                return Action.SKIP
            action = Action.MANUAL
        elif not posted_before:
            if not relevant:
                return Action.SKIP
            if not force and stream.baseline_at and product.issued_at <= stream.baseline_at:
                return Action.SKIP
            action = Action.MANUAL if force else Action.NEW
        else:
            if force:
                return Action.SKIP
            action = Action.UPDATED

        last = series.order_by("-posted_at").select_related("spc_product").first()
        previous = (
            msg.spc_state(last.spc_product, _spc_relevant(stream, last.spc_product))
            if last
            else None
        )
        changed = previous is not None and msg.spc_state(product, relevant) != previous

        config = _config()
        subject = {"spc_product": product, "source_issued_at": product.issued_at}
        try:
            method, transport = _transport(stream, config)
        except NotConfigured as exc:
            _log(stream, config.delivery_method, action, False, now, error=str(exc), **subject)
            return action

        try:
            boundaries = [o.boundary for o in selected if o.boundary is not None]
            if action != Action.UPDATED:
                image = _spc_image(transport, method, product, boundaries)
                if product.kind == SpcProduct.Kind.MD:
                    text, blocks_ = msg.spc_md_message(product, image)
                else:
                    text, blocks_ = msg.spc_outlook_message(product, relevant, offices, image)
                posted = _send(stream, method, transport, text, blocks_)
                _log(stream, method, action, True, now, posted=posted, **subject)
                return action

            if method == DeliveryMethod.BOT and copies:
                image = _spc_image(transport, method, product, boundaries)
                text, blocks_ = msg.spc_outlook_message(product, relevant, offices, image)
                edited, stale = _edit_copies(transport, copies, text, blocks_)
                if not edited:
                    _log(stream, method, action, False, now, error=stale, **subject)
                    return action
                newest = copies[0]
                # Every update gets a reply on that post (broadcast when the risk changed).
                reply_text, reply_blocks = msg.spc_reply(product, relevant, offices, previous)
                posted = transport.post(
                    newest.channel_id, reply_text, reply_blocks, newest.ts,
                    reply_broadcast=changed,
                )  # fmt: skip
                thread_ts = newest.ts
                _log(
                    stream, method, action, True, now, posted=posted, thread_ts=thread_ts,
                    error=stale, **subject,
                )  # fmt: skip
                return action
            reply_text, reply_blocks = msg.spc_reply(product, relevant, offices, previous)
            text, blocks_ = msg.spc_outlook_message(product, relevant, offices, None)
            posted = _send(stream, method, transport, reply_text, reply_blocks + blocks_)
            _log(stream, method, action, True, now, posted=posted, **subject)
            return action
        except DeliveryError as exc:
            _log(stream, method, action, False, now, error=str(exc), **subject)
            if exc.retry_after is not None:
                raise
            return action
