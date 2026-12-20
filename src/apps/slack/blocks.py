"""Slack Block Kit messages for alerts, LSRs, HWOs, and tests."""

from django.conf import settings
from django.utils import timezone

from apps.alerts import vtec as vtec_mod

from . import cards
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


def site_zone():
    """The site's default time zone (Config → Reports), for Slack's local times."""
    from zoneinfo import ZoneInfo

    from apps.reports import config

    try:
        return ZoneInfo(config.get()["default_tz"])
    except Exception:  # noqa: BLE001  a bad setting just drops the local time
        return None


def _z(dt, with_date=True):
    """The site's local time (owner request 2026-12-19, replacing UTC-and-local from
    2026-12-03): "19:34 CST Dec 02". UTC ("01:34Z Dec 03") only if no site zone is set."""
    if not dt:
        return "—"
    from datetime import UTC

    zone = site_zone()
    if zone is None:
        utc = dt.astimezone(UTC)
        return utc.strftime("%H:%MZ %b %d") if with_date else utc.strftime("%H:%MZ")
    local = dt.astimezone(zone)
    return f"{local:%H:%M %Z %b %d}" if with_date else f"{local:%H:%M %Z}"


def _truncate(text, limit):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _image_element(image, alt):
    """An image as a section's accessory (a thumbnail beside it)."""
    if image.get("slack_file_id"):
        return {"type": "image", "slack_file": {"id": image["slack_file_id"]}, "alt_text": alt}
    return {"type": "image", "image_url": image["image_url"], "alt_text": alt}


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
    if getattr(alert, "is_test", False):  # a test warning made in the app
        emoji, event = f"🧪 {emoji}", f"TEST {event}"
    area = _truncate(alert.area_desc, 70)
    office = f" ({alert.office_id})" if alert.office_id else ""
    return f"{emoji} {event} — {area}{office}"


def temperatures_text(temperatures):
    """'*Current conditions:* Birmingham 98°F (heat index 107°F, forecast high 101°F) · …'"""
    parts = []
    for t in temperatures or []:
        heat = t["kind"] == "heat"
        details = []
        if t["index_f"] is not None and t["index_f"] != t["now_f"]:
            details.append(f"{'heat index' if heat else 'wind chill'} {t['index_f']}°F")
        if t["forecast_f"] is not None:
            details.append(f"forecast {'high' if heat else 'low'} {t['forecast_f']}°F")
        now = f"{t['now_f']}°F" if t["now_f"] is not None else "n/a now"
        parts.append(f"{t['city']} {now}" + (f" ({', '.join(details)})" if details else ""))
    return "*Current conditions:* " + " · ".join(parts) if parts else ""


def _after_issue(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} min {seconds % 60:02d} s"


def source_note(alert, version):
    """Which feed brought this message and how long after issue, e.g. "📡 Via NWWS-OI,
    6 s after issue". Explains a slow post: the API usually lags issue by 1–3 minutes.
    The API's copy of a message NWWS-OI posted first credits both."""
    from apps.alerts.ingest import find_twin
    from apps.alerts.models import AlertVersion

    if not version.sent_at or not version.received_at:
        return ""
    lag = (version.received_at - version.sent_at).total_seconds()
    if version.source == AlertVersion.Source.NWWS:
        return f"📡 Via NWWS-OI, {_after_issue(lag)} after issue"
    first = None
    if version.vtec:
        first = find_twin(alert, version.vtec, version.sent_at, version.source)
    if first is not None and first.received_at <= version.received_at:
        early = (first.received_at - first.sent_at).total_seconds()
        return (
            f"📡 Via NWWS-OI, {_after_issue(early)} after issue · "
            f"full text from the NWS alerts API, {_after_issue(lag)} after issue"
        )
    return f"📡 Via the NWS alerts API, {_after_issue(lag)} after issue"


def alert_message(
    alert, version, action, image=None, nws_url=None, temperatures=None, report_url=None,
    source=None, inside="", mentions=(), inside_table="",
):  # fmt: skip
    """(fallback text, blocks) for an alert post or root-message edit, in the layout chosen
    in Config → Slack Streams → Alert cards (apps.slack.cards). `source`: the source_note
    line, or None to leave it out. `inside`: who and what is inside it now
    (apps.whereabouts.inside.slack_text), left out once it's over. `mentions`: Slack user
    IDs of members inside who asked to be @-mentioned."""
    cfg = cards.get()
    ended = action in (Action.CANCELLED, Action.EXPIRED)
    here = not ended and alert.event_type.name in cfg["here_types"]
    shout = " ".join(f"<@{m}>" for m in mentions) if mentions and not ended else ""
    thumb = cfg["small_maps"] == "thumbnail" and not _is_warning(alert)
    kwargs = {"nws_url": nws_url, "temperatures": temperatures, "report_url": report_url,
              "source": source, "inside": inside, "thumb": thumb}  # fmt: skip
    if cfg["layout"] == "classic":
        text, blocks = _classic_alert_message(alert, version, action, image, **kwargs)
        lead = _lead(here, shout, alert)
        if lead:
            blocks.insert(0, {"type": "section", "text": {"type": "mrkdwn", "text": lead}})
        return text, blocks
    return _card_alert_message(alert, version, action, image, here=here, shout=shout,
                               inside_table=inside_table, **kwargs)  # fmt: skip


def _is_warning(alert):
    et = alert.event_type
    return getattr(et, "significance", "") == "W" or et.name.endswith(" Warning")


def _lead(here, shout, alert):
    """The line above a post that notifies: @here (Config, per alert type) and the members
    inside who asked to be mentioned."""
    parts = []
    if here:
        parts.append(f"<!here> {alert.event_type.emoji or FALLBACK_EMOJI} {alert.event_type.name}")
    if shout:
        parts.append(f"📍 Inside: {shout}")
    return " · ".join(parts)


def _alert_links(alert, version, report_url, nws_url):
    """[(label, url)] for an alert post, most useful first."""
    from apps.alerts.links import iem_cow_url, iem_product_url

    links = []
    if report_url:
        links.append(("📝 Report what you see", report_url))
    if nws_url:
        links.append(("NWS hazard page", nws_url))
    product_url = iem_product_url(version)
    if product_url:
        links.append(("IEM product text", product_url))
    primary = vtec_mod.primary(vtec_mod.parse_all(version.vtec))
    if primary and alert.vtec_year:
        links.append(("IEM event page", primary.iem_url(alert.vtec_year)))
    cow_url = iem_cow_url(primary, version.sent_at, alert.ends_at or alert.expires_at)
    if cow_url:
        links.append(("IEM Cow verification", cow_url))
    if not version.cap_id.startswith(("nwws:", "urn:test:")):
        links.append(("NWS alert data", f"https://api.weather.gov/alerts/{version.cap_id}"))
    return links


COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def alert_facts(alert, version):
    """[(label, value)] for the card's grid: times, then what the NWS says about the hazard
    (tornado, hail, wind, damage threat, motion), only those it gives."""
    from apps.alerts.radar import storm_motion

    end = alert.ends_at or alert.expires_at
    facts = [("Until", _z(end)), ("Issued", _z(version.sent_at))]
    params = (version.raw or {}).get("properties", {}).get("parameters", {}) or {}

    def first(key):
        values = params.get(key) or []
        return str(values[0]).strip() if values else ""

    detection = {
        "tornadoDetection": "Tornado",
        "waterspoutDetection": "Waterspout",
        "flashFloodDetection": "Flash flood",
        "snowSquallDetection": "Snow squall",
    }
    for key, label in detection.items():
        if first(key):
            facts.append((label, first(key).capitalize()))
    hail = first("maxHailSize")
    try:
        if hail and float(hail.split()[0]) > 0:
            facts.append(("Hail", f"{hail.split()[0]} in"))
    except ValueError:
        pass
    wind = first("maxWindGust")
    if wind and not wind.startswith("0"):
        facts.append(("Wind", wind.lower()))
    for key in ("tornadoDamageThreat", "flashFloodDamageThreat", "thunderstormDamageThreat"):
        if first(key):
            facts.append(("Damage threat", first(key).capitalize()))
            break
    motion = storm_motion(version)
    if motion:
        deg_from, knots = motion
        toward = COMPASS[round(((deg_from + 180) % 360) / 45) % 8]
        facts.append(("Moving", f"{toward} at {round(knots * 1.15078)} mph"))
    return facts[:10]


def _card_alert_message(
    alert, version, action, image, nws_url=None, temperatures=None, report_url=None,
    source=None, inside="", thumb=False, here=False, shout="", inside_table="",
):  # fmt: skip
    """The card layout: a coloured bar (the alert type's colour; grey once it's over). Slack
    shows only the first few blocks of a card before "Show more" (owner request
    2026-12-19), so those are the title, the map, one block with the area, the times on one
    line and the hazard facts, and the buttons; the headline, temperatures, links and who's
    inside (a table, with the list as Slack's fallback) fold below."""
    from apps.slack.maps import hazard_style

    title = alert_title(alert, version)
    ended = action in (Action.CANCELLED, Action.EXPIRED)
    color = "#9CA3AF" if ended else hazard_style(
        alert.event_type.name, True, getattr(alert.event_type, "color_hex", None)
    ).outline  # fmt: skip
    blocks = [cards.color_block(color, _lead(here, shout, alert))]
    heading = title.split(" — ", 1)[0]
    status = {Action.UPDATED: "🔄 UPDATED · ", Action.CANCELLED: "❌ CANCELLED · ",
              Action.EXPIRED: "⌛ EXPIRED · "}.get(action, "")  # fmt: skip
    head = {"type": "plain_text", "emoji": True, "text": _truncate(status + heading, 150)}
    blocks.append({"type": "header", "text": head})
    alt = f"Map of {alert.event_type.name}"
    if not (thumb and image):
        blocks.extend(_image_block(image, alt))
    where = _esc(_truncate(alert.area_desc, 280)) or "—"
    if alert.office_id:
        where += f" · NWS {alert.office_id}"
    facts = alert_facts(alert, version)
    times = " · ".join(f"*{k}* {_esc(v)}" for k, v in facts[:2])
    hazards = " · ".join(f"*{_esc(k)}:* {_esc(v)}" for k, v in facts[2:])
    summary = {"type": "section", "text": {"type": "mrkdwn",
               "text": "\n".join(x for x in (where, times, hazards) if x)}}  # fmt: skip
    if thumb and image:
        summary["accessory"] = _image_element(image, alt)
    blocks.append(summary)
    links = _alert_links(alert, version, None if ended else report_url, nws_url)
    buttons = _buttons(alert, links, ended)
    if buttons:
        blocks.append({"type": "actions", "elements": buttons})
    # Below the fold:
    if version.headline and not _is_warning(alert):
        blocks.append({"type": "section", "text": {
            "type": "plain_text", "text": _truncate(version.headline, 600)}})  # fmt: skip
    conditions = temperatures_text(temperatures)
    if conditions:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": conditions}})
    shown = {b["url"] for b in buttons}
    info = [f"ID `{alert.warning_id}`"] if getattr(alert, "warning_id", "") else []
    info.append(f"{version.severity or '?'}/{version.urgency or '?'}")
    info += [f"<{url}|{label}>" for label, url in links if url not in shown]
    elements = [{"type": "mrkdwn", "text": " · ".join(info)}]
    if source:
        elements.append({"type": "mrkdwn", "text": source})
    blocks.append({"type": "context", "elements": elements})
    if inside and not ended:
        blocks.append({"type": "divider"})
        if inside_table:
            # Slack's markdown block draws a real table; the list stands in if Slack won't
            # take it here (apps.slack.cards.to_message).
            blocks.append({"type": "markdown", "text": inside_table})
            blocks[0]["inside_fallback"] = inside
        else:
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": inside}})
    prefix = {Action.CANCELLED: "CANCELLED: ", Action.EXPIRED: "EXPIRED: ",
              Action.UPDATED: "UPDATED: "}  # fmt: skip
    return prefix.get(action, "") + title, blocks


def _button(action_id, text, url, style=None):
    out = {"type": "button", "action_id": action_id, "url": url,
           "text": {"type": "plain_text", "text": text, "emoji": True}}  # fmt: skip
    if style:
        out["style"] = style
    return out


def _buttons(alert, links, ended):
    """Open on map and Who's inside (this site), Report, and the NWS text: link buttons,
    which need no interactivity set up in the Slack app."""
    base = getattr(settings, "PUBLIC_BASE_URL", "").rstrip("/")
    out = []
    if base and getattr(alert, "pk", None) and not ended:
        et = alert.event_type
        danger = (getattr(et, "phenomenon", ""), getattr(et, "significance", "")) == ("TO", "W")
        url = f"{base}/?alert={alert.pk}"
        out.append(_button("open_map", "🗺️ Open on map", url, "danger" if danger else "primary"))
        out.append(_button("inside", "👥 Who's inside", f"{url}&detail=1"))
    by_label = dict(links)
    if by_label.get("📝 Report what you see"):
        out.append(_button("report", "📝 Report", by_label["📝 Report what you see"]))
    text_url = by_label.get("IEM product text") or by_label.get("NWS alert data")
    if text_url:
        out.append(_button("nws_text", "📄 NWS text", text_url))
    return out


def _classic_alert_message(
    alert, version, action, image=None, nws_url=None, temperatures=None, report_url=None,
    source=None, inside="", thumb=False,
):  # fmt: skip
    """The earlier single-column post (Config → Slack Streams → Alert cards → Classic)."""
    title = alert_title(alert, version)
    shown_title = f"~{title}~" if action in (Action.CANCELLED, Action.EXPIRED) else title
    blocks = []
    if action in BANNERS:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": BANNERS[action]}})
    heading = {"type": "section", "text": {"type": "mrkdwn", "text": f"*{shown_title}*"}}
    if thumb and image:  # Config → Alert cards: a thumbnail for watches and advisories
        heading["accessory"] = _image_element(image, f"Map of {alert.event_type.name}")
    blocks.append(heading)
    if version.headline:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "plain_text", "text": _truncate(version.headline, 2900)},
            }
        )
    end = alert.ends_at or alert.expires_at
    warning_id = getattr(alert, "warning_id", "")
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Issued {_z(version.sent_at)} · Until {_z(end)} · "
                    f"{(version.severity or '?')}/{(version.urgency or '?')} · "
                    + (f"ID `{warning_id}` · " if warning_id else "")
                    + "Official NWS product",
                }
            ]
            + ([{"type": "mrkdwn", "text": source}] if source else []),
        }
    )
    conditions = temperatures_text(temperatures)
    if conditions:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": conditions}})
    if inside and action not in (Action.CANCELLED, Action.EXPIRED):
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": inside}})
    if not (thumb and image):
        blocks.extend(_image_block(image, f"Map of {alert.event_type.name}"))
    from apps.alerts.links import iem_cow_url, iem_product_url

    links = []
    if report_url and action not in (Action.CANCELLED, Action.EXPIRED):
        links.append(f"<{report_url}|📝 Report what you see>")
    if nws_url:
        links.append(f"<{nws_url}|NWS hazard page>")
    product_url = iem_product_url(version)
    if product_url:
        links.append(f"<{product_url}|IEM product text>")
    primary = vtec_mod.primary(vtec_mod.parse_all(version.vtec))
    if primary and alert.vtec_year:
        links.append(f"<{primary.iem_url(alert.vtec_year)}|IEM event page>")
    cow_url = iem_cow_url(primary, version.sent_at, alert.ends_at or alert.expires_at)
    if cow_url:
        links.append(f"<{cow_url}|IEM Cow verification>")
    if (not links or links[-1].endswith("Report what you see>")) and not version.cap_id.startswith(
        "nwws:"
    ):
        links.append(f"<https://api.weather.gov/alerts/{version.cap_id}|NWS alert data>")
    if links:
        blocks.append(
            {"type": "context", "elements": [{"type": "mrkdwn", "text": " · ".join(links)}]}
        )
    prefix = {
        Action.CANCELLED: "CANCELLED: ",
        Action.EXPIRED: "EXPIRED: ",
        Action.UPDATED: "UPDATED: ",
    }
    return prefix.get(action, "") + title, blocks


def alert_thread_reply(alert, version, action, source=None):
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
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    if source and action != Action.EXPIRED:  # expiry is our clock, not a new message
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": source}]})
    return text, blocks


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
    if report.geom is not None:
        from apps.alerts.links import google_maps_url

        where = google_maps_url(report.geom.y, report.geom.x)
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"<{where}|📍 Open in Google Maps> "
                        f"({report.geom.y:.3f}, {report.geom.x:.3f})",
                    }
                ],
            }
        )
    return ("CORRECTED: " if corrected else "") + title, blocks


TEXT_PRODUCT_TITLES = {
    "HWO": ("📄", "Hazardous Weather Outlook"),
    "FTM": ("📡", "Radar status message"),
    "PNS": ("📢", "Public Information Statement"),
}


def text_product_message(product):
    office = product.office.name or product.office_id
    emoji, name = TEXT_PRODUCT_TITLES.get(product.product_type, ("📄", product.product_type))
    title = f"{emoji} {name} ({product.product_type}) — {office} ({_z(product.issued_at)})"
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


# --- SPC ----------------------------------------------------------------------------------

SPC_CATEGORY_EMOJI = {
    "TSTM": "⛈️", "MRGL": "🟢", "SLGT": "🟡", "ENH": "🟠", "MDT": "🔴", "HIGH": "🟣",
}  # fmt: skip
SPC_KIND_EMOJI = {"D48": "📅", "FW1": "🔥", "FW2": "🔥", "MD": "📝"}
HAZARD_NAMES = {"torn": "Tornado", "wind": "Wind", "hail": "Hail"}


def _pct(label):
    try:
        return f"{round(float(label) * 100)}%"
    except (TypeError, ValueError):
        return label or "?"


def spc_state(product, relevant):
    """What a reader sees about their CWAs; a change in this triggers a thread reply."""
    return (relevant, product.max_category if relevant else "", tuple(product.overlap_offices))


def spc_headline(product, relevant, offices):
    from apps.alerts.spc import CATEGORY_NAMES

    kind = product.get_kind_display()
    where = ", ".join(product.overlap_offices) or offices
    if not relevant:
        return f"✅ SPC {kind}: not in the outlook for {offices} (issued {_z(product.issued_at)})"
    if product.kind in ("D1", "D2", "D3"):
        cat = product.max_category
        emoji = SPC_CATEGORY_EMOJI.get(cat, "⛈️")
        return (
            f"{emoji} SPC {kind}: {CATEGORY_NAMES.get(cat, cat)} over {where} "
            f"(issued {_z(product.issued_at)})"
        )
    label = product.max_category
    shown = _pct(label) if label.startswith("0.") else label
    emoji = SPC_KIND_EMOJI.get(product.kind, "📄")
    return f"{emoji} SPC {kind}: {shown} area over {where} (issued {_z(product.issued_at)})"


def spc_outlook_message(product, relevant, offices, image=None):
    title = spc_headline(product, relevant, offices)
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}}]
    lines = []
    categories = product.details.get("categories") or {}
    if relevant and len(categories) > 1:
        lines.append("By CWA: " + ", ".join(f"{k} {v}" for k, v in sorted(categories.items())))
    probabilities = product.details.get("probabilities") or {}
    if relevant and probabilities:
        parts = []
        for hazard, value in probabilities.items():
            text = HAZARD_NAMES.get(hazard, hazard)
            if value.get("max"):
                text += f" {_pct(value['max'])}"
            if value.get("intensity"):  # SPC Conditional Intensity Group 1-3
                text += f" (intensity group {value['intensity']})"
            elif value.get("significant"):  # the older hatched area
                text += " (significant)"
            parts.append(text)
        lines.append("Peak probabilities over your CWA: " + " · ".join(parts))
    areas = product.details.get("areas") or {}
    if relevant and areas:
        lines.append(" · ".join(f"{k.upper()}: {', '.join(v)}" for k, v in sorted(areas.items())))
    if lines:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}})
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Issued {_z(product.issued_at)} · Valid {_z(product.valid_from)} – "
                    f"{_z(product.valid_to)}"
                    + (f" · {product.forecaster}" if product.forecaster else "")
                    + f" · <{product.source_url}|SPC page>",
                }
            ],
        }
    )
    blocks.extend(_image_block(image, f"SPC {product.get_kind_display()}"))
    return title, blocks


def spc_reply(product, relevant, offices, previous_state):
    from apps.alerts.spc import CATEGORY_NAMES

    previous_state = previous_state or (False, "", ())
    was_relevant, was_cat, _ = previous_state
    unchanged = spc_state(product, relevant) == tuple(previous_state)
    if unchanged and relevant:
        name = CATEGORY_NAMES.get(product.max_category, product.max_category or "risk area")
        where = ", ".join(product.overlap_offices)
        text = f"🔄 Updated by SPC (issued {_z(product.issued_at)}): still {name} over {where}."
    elif unchanged:
        text = f"🔄 Updated by SPC (issued {_z(product.issued_at)}): still not over {offices}."
    elif not relevant:
        text = (
            f"🔄 Updated by SPC: {offices} is no longer in the {product.get_kind_display()} "
            f"(issued {_z(product.issued_at)})."
        )
    elif not was_relevant:
        text = f"⚠️ {offices} is now in the {product.get_kind_display()}: " + spc_headline(
            product, True, offices
        )
    elif product.max_category != was_cat:
        old = CATEGORY_NAMES.get(was_cat, was_cat or "none")
        new = CATEGORY_NAMES.get(product.max_category, product.max_category)
        where = ", ".join(product.overlap_offices)
        text = (
            f"🔄 Updated by SPC: risk over {where} {old} → {new} (issued {_z(product.issued_at)})."
        )
    else:
        where = ", ".join(product.overlap_offices)
        text = f"🔄 Updated by SPC: area now over {where} (issued {_z(product.issued_at)})."
    return text, [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]


def spc_md_message(product, image=None):
    d = product.details
    title = f"📝 SPC Mesoscale Discussion #{product.md_number} — {_truncate(d.get('areas'), 120)}"
    lines = []
    if d.get("concerning"):
        lines.append(f"*Concerning:* {d['concerning']}")
    if d.get("watch_probability") is not None:
        lines.append(f"*Probability of watch issuance:* {d['watch_probability']}%")
    if d.get("summary"):
        lines.append(_truncate(d["summary"], 2500))
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}}]
    if lines:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}})
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Valid {_z(product.valid_from)} – {_z(product.valid_to)}"
                    f" · Over {', '.join(product.overlap_offices) or '?'}"
                    f" · <{product.source_url}|SPC MD page>",
                }
            ],
        }
    )
    blocks.extend(_image_block(image, f"SPC MD {product.md_number}"))
    return title, blocks


# --- spotter reports (FR-4) -----------------------------------------------------------------


def spotter_report_message(report, image=None, covering=(), now=None, relayed=None, photos=()):
    """Spotter report, clearly distinct from official NWS/LSR products (FR-4). `relayed`
    ({"by": callsign, "at": datetime}) marks it relayed to the NWS by net control.

    Never includes the reporter's phone or email, a third party's name or phone, or any
    injury / fatality information (CasualtyReport is not read here)."""
    from apps.reports import observations as O

    hazard = report.hazard
    obs = list(report.observations.all()) if hasattr(report, "observations") else []
    location = getattr(report, "location", None)
    where = report.location_text or (
        f"{location.y:.3f}, {location.x:.3f}" if location is not None else "location not given"
    )
    if obs:
        what = O.headline(getattr(report, "category", "severe"), obs)[2]
    else:  # older shape: hazard + magnitude only
        magnitude = ""
        if report.magnitude is not None:
            magnitude = f" {report.magnitude.normalize():f} {hazard.magnitude_unit}".rstrip()
        what = f"{hazard.label.upper()}{magnitude}"
    title = f"🔭 {what} — {where}"
    who = " ".join(filter(None, [report.reporter_callsign, report.reporter_name])) or "anonymous"
    if relayed:
        at = _z(relayed["at"], with_date=False) if relayed.get("at") else ""
        by = f" by net control {_esc(relayed['by'])}" if relayed.get("by") else " by net control"
        header = f"✅ *Spotter report — relayed to NWS*{by}" + (f" at {at}" if at else "")
    else:
        header = "🔭 *Spotter report* — not an official NWS report"
    edited_at = _last_edit(report)
    if edited_at:
        header += f" · ✏️ _edited by the sender {_z(edited_at, with_date=False)}_"
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": header}},
        {"type": "section", "text": {"type": "plain_text", "text": _truncate(title, 2900)}},
    ]
    if obs:
        lines = "\n".join(f"• {O.describe(o)}" for o in obs)
        blocks.append(
            {"type": "section", "text": {"type": "plain_text", "text": _truncate(lines, 2900)}}
        )
    place = _place_line(report, where)
    if place:
        blocks.append(
            {"type": "section", "text": {"type": "plain_text", "text": _truncate(place, 2900)}}
        )
    if report.notes:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "plain_text", "text": _truncate(report.notes, 2900)},
            }
        )
    photo_line = _photo_line(report, shown=len(photos))
    if photo_line:
        blocks.append(_mrkdwn(photo_line))
    alert = getattr(report, "alert", None)
    regarding = ""
    if getattr(report, "is_test", False):
        regarding = f"TEST {report.test_of}"
        blocks.append(
            _mrkdwn(
                f"📌 *In response to:* TEST {report.test_of}\n"
                "*Warning ID:* TEST (not a real warning)\n"
                f"_{_responding_note(report.test_of)}_"
            )
        )
    elif alert is not None and alert.latest_version_id:
        regarding = alert.event_type.name + (f" {alert.warning_id}" if alert.warning_id else "")
        id_line = f"*Warning ID:* `{alert.warning_id}` · " if alert.warning_id else ""
        blocks.append(
            _mrkdwn(
                "📌 *In response to:* " + alert_title(alert, alert.latest_version) + "\n"
                + id_line + alert_state(alert, now) + "\n"
                + f"_{_responding_note(alert.event_type.name)}_"
            )
        )  # fmt: skip
    if covering:
        lines = [
            f"• {alert_title(a, a.latest_version)}"
            + (f" · `{a.warning_id}`" if a.warning_id else "")
            + f" · {alert_state(a, now)}"
            for a in covering
            if a.latest_version_id
        ]
        if lines:
            blocks.append(
                _mrkdwn("📍 *Reported location is inside active warning(s):*\n" + "\n".join(lines))
            )
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Observed {_observed(report)} · {_source_text(report)}"
                    + f" · Reported by {_esc(who)}"
                    + (
                        " (🎓 trained spotter)"
                        if getattr(report, "reporter_trained", False)
                        else ""
                    )
                    + " · "
                    "User-submitted, not an official NWS product",
                }
            ],
        }
    )
    blocks.extend(_image_block(image, f"Map of {hazard.label} report"))
    for i, photo in enumerate(photos, start=1):
        blocks.extend(_image_block(photo, f"Spotter's photo {i} of {hazard.label}"))
    text = ("Spotter report (relayed to NWS): " if relayed else "Spotter report: ") + title
    if regarding:
        text += f" (re: {regarding})"
    return text, blocks


def _esc(text):
    """Escape user text for Slack mrkdwn."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _observed(report):
    """UTC and site time; plus the reporter's own zone when it's a different one:
    '01:34Z Dec 03 (19:34 CST Dec 02) · entered 20:34 EST'."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    text = _z(report.observed_at)
    zone = getattr(report, "observed_tz", "")
    site = site_zone()
    if zone and (site is None or zone != getattr(site, "key", "")):
        try:
            local = report.observed_at.astimezone(ZoneInfo(zone))
            text += f" · entered {local:%H:%M %Z}"
        except ZoneInfoNotFoundError:
            pass
    return text


def spotter_report_photos_message(report, images):
    """Webhook mode: photos that arrived after the report was posted (posts can't be
    edited), as one follow-up message."""
    where = report.location_text or (
        f"{report.location.y:.3f}, {report.location.x:.3f}" if report.location else ""
    )
    who = " ".join(filter(None, [report.reporter_callsign, report.reporter_name])) or "a spotter"
    count = len(images)
    head = f"📷 *{count} photo{'s' if count != 1 else ''}* for the spotter report from {_esc(who)}"
    if where:
        head += f" — {_esc(where)}"
    blocks = [_mrkdwn(head)]
    for i, image in enumerate(images, start=1):
        blocks.extend(_image_block(image, f"Spotter's photo {i}"))
    return f"Photos for spotter report #{report.pk}", blocks


def _photo_line(report, shown=0):
    """FR-56/105: the photos (shown below the post, or on the site for signed-in users),
    the sender's photo links, or the no-photo answer they gave."""
    from django.conf import settings

    from apps.reports.observations import PHOTO_STATUSES

    status = getattr(report, "photo_status", "")
    manager = getattr(report, "photos", None)
    if manager is None or getattr(report, "pk", None) is None:
        return ""
    rows = [p for p in manager.all() if p.hidden_at is None]
    images = sum(1 for p in rows if p.file_name)
    links = [p.link_url for p in rows if p.kind == "link"]
    lines = []
    if images and shown >= images:
        lines.append(f"📷 *{images} photo{'s' if images != 1 else ''}* below")
    elif images:
        site = (getattr(settings, "PUBLIC_BASE_URL", "") or "").rstrip("/")
        where = f"<{site}/|the storm spotter site>" if site.startswith("http") else "the site"
        lines.append(
            f"📷 *{images} photo{'s' if images != 1 else ''}* on {where} (sign in to see them)"
        )
    safe = [u for u in links if not any(c in u for c in "<>| ")]
    if safe:
        lines.append(
            "🔗 Photo links: " + " · ".join(f"<{u}|link {i}>" for i, u in enumerate(safe, start=1))
        )
    if not lines and status in ("slack", "on_request"):
        lines.append(f"📷 {PHOTO_STATUSES[status]}")
    return "\n".join(lines)


def _source_text(report):
    """Where the report came from. Third parties' names and phones are never posted."""
    from apps.reports.observations import SOURCE_SHORT

    source = getattr(report, "source", "self") or "self"
    label = SOURCE_SHORT.get(source, source)
    if source == "ham" and report.source_callsign:
        label += f" {_esc(report.source_callsign)}"
    if source == "social" and report.source_url:
        label += f": {_esc(report.source_url)}"
        if report.source_comment:
            label += f" ({_esc(report.source_comment)})"
    return f"Source: {label}"


def _place_line(report, where):
    """The location as given, and whether it's on the map."""
    mode = getattr(report, "location_mode", "")
    if mode not in ("cross_streets", "landmark"):
        return ""  # a pin: its comment is already the title's place
    status = getattr(report, "geocode_status", "")
    if getattr(report, "location", None) is not None:
        note = "approximate location, looked up from the text"
    elif status == "off":
        note = "not on the map (lookup turned off)"
    else:
        note = "not on the map: the place couldn't be found"
    line = f"📍 {where} — {note}"
    if getattr(report, "location_comment", ""):
        line += f"\n{report.location_comment}"
    return line


def _mrkdwn(text):
    return {"type": "section", "text": {"type": "mrkdwn", "text": _truncate(text, 2900)}}


def _responding_note(what):
    return (
        f"Filed from the “Report what you see” link on this {what}: the spotter's "
        "observation for it, not an NWS update."
    )


def alert_state(alert, now=None):
    """'In effect until 21:45Z', 'Expired 21:45Z' or 'Cancelled', as of now."""
    now = now or timezone.now()
    end = alert.ends_at or alert.expires_at
    if alert.status == "cancelled":
        return "Cancelled"
    if alert.status == "expired" or (end is not None and end <= now):
        return f"Expired {_z(end)}" if end else "Expired"
    return f"In effect until {_z(end)}" if end else "In effect"


# --- test messages --------------------------------------------------------------------------

TEST_HEADER = "🧪 TEST MESSAGE ONLY 🧪"


def mark_test(text, blocks, what, sent_by):
    """Wrap any message as a test: big bold header on top (Slack header block), a bold
    disclaimer at the bottom, and the notification text prefixed."""
    header = {"type": "header", "text": {"type": "plain_text", "text": TEST_HEADER, "emoji": True}}
    footer = {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": f"*TEST MESSAGE ONLY — this is not a real {what}. "
            f"Sent from Storm Spotter Suite by {sent_by}.*",
        },
    }
    return f"TEST MESSAGE ONLY — {text}", [header, *blocks, footer]


def _last_edit(report):
    """When the sender last edited it (FR-66), or None."""
    edits = getattr(report, "edits", None)
    if edits is None or not getattr(report, "pk", None):
        return None
    try:
        latest = edits.order_by("-edited_at").first()
    except Exception:
        return None
    return latest.edited_at if latest else None


def spotter_report_edit_message(report, edit, thread=True):
    """What an edit changed, in public terms only (FR-66): a threaded reply under the post in
    bot mode, a short correction post in webhook mode. Never sources' contacts or injuries /
    fatalities."""
    from apps.reports.editing import summary

    changes = summary(edit.changes, public_only=True)
    when = _z(edit.edited_at, with_date=False)
    if thread:
        text = f"✏️ Edited by the sender at {when}: {changes}"
        return text, [_mrkdwn(f"✏️ *Edited by the sender* at {when}"), _plain(changes)]
    who = " ".join(filter(None, [report.reporter_callsign, report.reporter_name])) or "a spotter"
    headline = report.location_text or ""
    text = f"✏️ Correction to a spotter report from {who}: {changes}"
    return text, [
        _mrkdwn(
            f"✏️ *Correction to a spotter report* from {_esc(who)}"
            + (f" — {_esc(headline)}" if headline else "")
            + f" · {when}"
        ),
        _plain(changes),
    ]


def _plain(text):
    return {"type": "section", "text": {"type": "plain_text", "text": _truncate(text, 2900)}}


def spotter_report_removed_message(report):
    """What a rejected report's Slack post becomes: none of the report's content, and not
    who removed it or why (owner decision 2026-12-02)."""
    text = "Spotter report removed by net control/admin"
    return text, [_mrkdwn(f"🚫 *{text}*")]
