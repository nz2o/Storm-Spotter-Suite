"""How NWS alert posts look in Slack (owner request 2026-12-19), Config → Slack Streams →
Alert cards (core_site_setting "slack.alert_cards"):

- layout: "card" (a coloured bar in the alert type's colour, a large title, a grid of the
  key facts, buttons) or "classic" (the earlier single-column post).
- small_maps: "large" or "thumbnail": the map on watches, advisories and statements
  (warnings always get the large map).
- mention_inside: list members inside the alert as Slack @-mentions, for those who opt in
  (Places → Location tracking); off by default.
- here_types: alert types (event type names) whose posts start with @here.

The coloured bar needs Slack's "attachment" wrapper: blocks.alert_message marks such a post
with a COLOR_BLOCK first, and apps.slack.delivery moves the blocks into an attachment of
that colour when sending, so the rest of the relay keeps handling a plain list of blocks.
"""

from apps.core.models import SiteSetting

KEY = "slack.alert_cards"
LAYOUTS = {"card": "Card: coloured bar, large title, key facts, buttons", "classic": "Classic"}
SMALL_MAPS = {"large": "Large map", "thumbnail": "Thumbnail beside the facts"}
DEFAULTS = {"layout": "card", "small_maps": "large", "mention_inside": False, "here_types": []}
COLOR_BLOCK = "sss_color"  # never sent: apps.slack.delivery turns it into the attachment


def get():
    try:
        row = SiteSetting.objects.filter(key=KEY).first()
    except Exception:  # noqa: BLE001  no database (some tests): the defaults
        return dict(DEFAULTS)
    saved = row.value if row and isinstance(row.value, dict) else {}
    out = dict(DEFAULTS)
    if saved.get("layout") in LAYOUTS:
        out["layout"] = saved["layout"]
    if saved.get("small_maps") in SMALL_MAPS:
        out["small_maps"] = saved["small_maps"]
    out["mention_inside"] = bool(saved.get("mention_inside"))
    here = saved.get("here_types")
    out["here_types"] = [str(n)[:100] for n in here][:100] if isinstance(here, list) else []
    return out


def save(values, by=None):
    value = {**get(), **values}
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return get()


def color_block(color, lead=""):
    """The marker apps.slack.delivery turns into a coloured attachment. lead: message text
    shown above the card (an @here line), else none."""
    return {"type": COLOR_BLOCK, "color": color, "lead": lead}


def to_message(text, blocks):
    """chat.postMessage / chat.update / webhook arguments for (text, blocks): a post with a
    COLOR_BLOCK goes as one coloured attachment holding the other blocks."""
    marker = next((b for b in blocks or [] if b.get("type") == COLOR_BLOCK), None)
    if marker is None:
        return {"text": text, "blocks": blocks}
    inner = [b for b in blocks if b is not marker]
    out = {
        "text": marker.get("lead") or "",
        "blocks": [],
        "attachments": [{"color": marker["color"], "fallback": text, "blocks": inner}],
    }
    if marker.get("inside_fallback") and any(b.get("type") == "markdown" for b in inner):
        # If Slack won't take the markdown table inside the card: the same card, with the
        # list. Popped by the sender before Slack sees it.
        listed = {"type": "section",
                  "text": {"type": "mrkdwn", "text": marker["inside_fallback"]}}  # fmt: skip
        out["_plain"] = [{**out["attachments"][0], "blocks": [
            listed if b.get("type") == "markdown" else b for b in inner]}]  # fmt: skip
    return out


def strip_images(kwargs):
    """The same message without image blocks or image accessories (Slack rejecting a map
    that's still processing), or None if it had none."""

    def clean(blocks):
        out = []
        for b in blocks:
            if b.get("type") == "image":
                continue
            if (b.get("accessory") or {}).get("type") == "image":
                b = {k: v for k, v in b.items() if k != "accessory"}
            out.append(b)
        return out

    changed = dict(kwargs)
    if kwargs.get("blocks"):
        changed["blocks"] = clean(kwargs["blocks"])
    if kwargs.get("attachments"):
        changed["attachments"] = [
            {**a, "blocks": clean(a.get("blocks") or [])} for a in kwargs["attachments"]
        ]
    return None if changed == kwargs else changed
