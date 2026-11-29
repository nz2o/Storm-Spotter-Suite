"""Slack Block Kit messages for alerts, LSRs, HWOs, and tests."""

from django.conf import settings

from apps.alerts import vtec as vtec_mod

from .decide import Action

FALLBACK_EMOJI = "⚠️"
LSR_EMOJI = {
    "HAIL": "🧊", "TORNADO": "🌪️", "FUNNEL CLOUD": "🌪️", "FLASH FLOOD": "🌊", "FLOOD": "🌊",
    "TSTM WND DMG": "💨", "TSTM WND GST": "💨", "NON-TSTM WND DMG": "💨",
    "NON-TSTM WND GST": "💨", "HEAVY RAIN": "🌧️", "SNOW": "❄️", "HEAVY SNOW": "❄️",
    "LIGHTNING": "⚡", "DEBRIS FLOW": "🪨",
}  # fmt: skip
BANNERS = {
    Action.UPDATED: "🔄 *UPDATED*",
    Action.CANCELLED: "❌ *CANCELLED*",
    Action.EXPIRED: "⌛ *EXPIRED*",
}


def _z(dt):
    return dt.strftime("%H:%MZ %b %d") if dt else "—"


def _truncate(text, limit):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _image_block(image, alt):
    if not image:
        return []
    if image.get("slack_file_id"):
        return [{"type": "image", "slack_file": {"id": image["slack_file_id"]}, "alt_text": alt}]
    return [{"type": "image", "image_url": image["image_url"], "alt_text": alt}]


def alert_title(alert, version):
    params = (version.raw or {}).get("properties", {}).get("parameters", {})
    if "CATASTROPHIC" in (params.get("tornadoDamageThreat") or []):
        emoji, event = "🌪️🚨", "TORNADO EMERGENCY"
    elif "CATASTROPHIC" in (params.get("flashFloodDamageThreat") or []):
        emoji, event = "🌊🚨", "FLASH FLOOD EMERGENCY"
    else:
        emoji, event = alert.event_type.emoji or FALLBACK_EMOJI, alert.event_type.name
    area = _truncate(alert.area_desc, 70)
    return f"{emoji} {event} — {area} ({alert.office_id})"


def alert_message(alert, version, action, image=None):
    """(fallback text, blocks) for an alert post or root-message edit."""
    title = alert_title(alert, version)
    shown_title = f"~{title}~" if action in (Action.CANCELLED, Action.EXPIRED) else title
    blocks = []
    if action in BANNERS:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": BANNERS[action]}})
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*{shown_title}*"}})
    if version.headline:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "plain_text", "text": _truncate(version.headline, 2900)},
            }
        )
    end = alert.ends_at or alert.expires_at
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Issued {_z(version.sent_at)} · Until {_z(end)} · "
                    f"{(version.severity or '?')}/{(version.urgency or '?')} · "
                    "Official NWS product",
                }
            ],
        }
    )
    blocks.extend(_image_block(image, f"Map of {alert.event_type.name}"))
    links = [f"<https://api.weather.gov/alerts/{version.cap_id}|NWS alert>"]
    primary = vtec_mod.primary(vtec_mod.parse_all(version.vtec))
    if primary and alert.vtec_year:
        links.append(f"<{primary.iem_url(alert.vtec_year)}|IEM event page>")
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": " · ".join(links)}]})
    prefix = {
        Action.CANCELLED: "CANCELLED: ",
        Action.EXPIRED: "EXPIRED: ",
        Action.UPDATED: "UPDATED: ",
    }
    return prefix.get(action, "") + title, blocks


def alert_thread_reply(alert, version, action):
    """Short threaded follow-up describing the change."""
    banner = BANNERS.get(action, "")
    lines = [f"{banner} {alert.event_type.name}"]
    if action == Action.UPDATED and version.headline:
        lines.append(_truncate(version.headline, 2500))
    if action == Action.EXPIRED:
        lines.append(f"Expired at {_z(alert.ends_at or alert.expires_at)}.")
    if action == Action.CANCELLED:
        lines.append(f"Cancelled by NWS {alert.office_id} at {_z(version.sent_at)}.")
    text = "\n".join(lines)
    return text, [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]


def lsr_message(report, corrected=False, image=None):
    emoji = LSR_EMOJI.get(report.event_type.upper(), "📋")
    mag = ""
    if report.magnitude is not None:
        mag = f" {report.magnitude.normalize():f} {report.magnitude_units}".rstrip()
    title = (
        f"{emoji} {report.event_type.upper()}{mag} — {report.location}, "
        f"{report.county} {report.state} ({report.office_id})"
    )
    blocks = []
    if corrected:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "✏️ *CORRECTED*"}})
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}})
    if report.remarks:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "plain_text", "text": _truncate(report.remarks, 2900)},
            }
        )
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Event {_z(report.event_at)} · Source: {report.source or '?'} · "
                    "NWS Local Storm Report",
                }
            ],
        }
    )
    blocks.extend(_image_block(image, f"Map of {report.event_type}"))
    return ("CORRECTED: " if corrected else "") + title, blocks


def text_product_message(product):
    office = product.office.name or product.office_id
    title = f"📄 {product.product_type} — {office} ({_z(product.issued_at)})"
    body = _truncate(product.product_text, 2800)
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"```{body}```"}},
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"<https://api.weather.gov/products/{product.product_id}|Full text>",
                }
            ],
        },
    ]
    return title, blocks


def test_message(stream):
    text = (
        f"✅ Test message from Storm Spotter Suite — stream *{stream.get_code_display()}* is "
        f"connected. ({settings.PUBLIC_BASE_URL})"
    )
    return text, [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
