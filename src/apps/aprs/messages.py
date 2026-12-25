"""APRS messages and bulletins in the app (FR-175 to FR-177), and Mic-E emergencies on Slack
(FR-173). Receive-only: nothing is ever acknowledged or answered.

Every 30 s (Config → Polling, "aprs_messages") the worker asks the monitor for what it kept
for this site since last time and files each one:

- **To a watched callsign** (Config → APRS → Watched callsigns, e.g. the club call): seen by
  that callsign's audience, and posted to its Slack channel if it has one.
- **To or from a person** who turned on APRS messages (Places → Location tracking): seen by
  them only; messages to them are also sent to them on Slack when they've linked it.
- **Bulletins** from senders heard in the area (or watched), after the group lists: shown
  when Config → APRS says so, and posted to the bulletins channel if set. NWS bulletins
  aren't kept: the app gets NWS products directly.

A sender's retries are one message (the monitor merges them; the count shows "×N").
"""

import logging
from datetime import datetime, timedelta

import redis
from django.conf import settings
from django.db.models import Max, Q
from django.utils import timezone

from apps.aprsmon.follow import Matcher

from . import client, config
from .models import AprsMessage

logger = logging.getLogger(__name__)

CURSOR_KEY = "sss:aprs:messages:since"
OVERLAP = timedelta(seconds=10)  # re-read a little; rows are matched by the monitor's id
EMERGENCY_KEY = "sss:aprs:emergency:{}"
EMERGENCY_EVERY = 3600  # one Slack post per station per hour


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def _when(text):
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


# --- who's asked for what -------------------------------------------------------------------


def people():
    """[(user, to calls, from calls)] for approved, active people with APRS messages on."""
    from apps.accounts.models import User, UserPresence
    from apps.accounts.presence import aprs_message_calls

    rows = (
        UserPresence.objects.filter(
            user__is_active=True,
            user__approval_status=User.Approval.APPROVED,
            user__callsign__isnull=False,
        )
        .exclude(aprs_messages="off")
        .select_related("user")
    )
    out = []
    for presence in rows:
        to, sent = aprs_message_calls(presence.user, presence)
        if to or sent:
            out.append((presence.user, to, sent))
    return out


def monitor_lists(cfg=None):
    """What the monitor is asked to keep (sent with the settings): watch, messages, bulletins."""
    cfg = cfg or config.get()
    if not cfg["enabled"]:
        return {"watch": [], "messages": {"to": [], "from": []}, "bulletins": False}
    to, sent = set(), set()
    for _, mine_to, mine_from in people():
        to.update(mine_to)
        sent.update(mine_from)
    return {
        "watch": config.watch_patterns(cfg),
        "messages": {"to": sorted(to), "from": sorted(sent)},
        "bulletins": cfg["bulletins"]["on"],
    }


def bulletin_parts(addressee):
    """BLN1ARES → ("1", "ARES"); BLNA → ("A", "")."""
    rest = addressee[3:]
    return rest[:1], rest[1:6]


def bulletin_wanted(addressee, cfg):
    if not addressee.startswith("BLN") or len(addressee) < 4:
        return False
    _, group = bulletin_parts(addressee)
    keep = [g for g in cfg["bulletins"]["keep"].split(",") if g]
    ignore = [g for g in cfg["bulletins"]["ignore"].split(",") if g]
    if group and group in ignore:
        return False
    return not keep or not group or group in keep


# --- the poll ----------------------------------------------------------------------------------


def poll(now=None):
    """File what the monitor kept since last time. Returns how many new messages."""
    cfg = config.get()
    if not cfg["enabled"] or not client.configured():
        return 0
    now = now or timezone.now()
    since = _since(now)
    try:
        data = client.get("/v1/messages", {"since": since.isoformat()}) or {}
    except client.MonitorUnavailable as exc:
        logger.info("APRS messages: %s", exc)
        return 0
    rows = data.get("messages") or []
    watched = [(w, Matcher([f"{w['call']}-*" if w["any_ssid"] else w["call"]]))
               for w in cfg["watched"]]  # fmt: skip
    folks = [(user, Matcher(to), Matcher(sent)) for user, to, sent in people()]
    new = 0
    for row in rows:
        if _file(row, cfg, watched, folks):
            new += 1
    if rows:
        last = _when(rows[-1].get("last_heard"))
        if last:
            _set_since(last)
    try:
        emergencies(cfg)
    except Exception:  # never let a Slack problem stop the messages
        logger.exception("APRS emergency check failed")
    try:
        from . import power

        power.check()  # possible power and coverage signs (FR-179), every 2 minutes
    except Exception:
        logger.exception("APRS power check failed")
    return new


def _since(now):
    try:
        text = _redis().get(CURSOR_KEY)
    except redis.RedisError:
        text = None
    when = _when(text) if text else None
    if when is None:
        when = AprsMessage.objects.aggregate(m=Max("last_heard"))["m"] or now - timedelta(hours=1)
    return when - OVERLAP


def _set_since(when):
    try:
        _redis().set(CURSOR_KEY, when.isoformat(), ex=7 * 86400)
    except redis.RedisError:
        pass


def _file(row, cfg, watched, folks):
    """Store or update one message. Returns True when it's new (and was posted)."""
    try:
        monitor_id = int(row["id"])
        first, last = _when(row["first_heard"]), _when(row["last_heard"])
        kind, source, addressee = row["kind"], row["source"][:9], row["addressee"][:9]
    except (KeyError, TypeError, ValueError):
        return False
    if first is None or last is None or kind not in AprsMessage.Kind.values:
        return False
    existing = AprsMessage.objects.filter(monitor_id=monitor_id).first()
    if existing is not None:
        changed = {"last_heard": last, "heard_count": max(1, int(row.get("heard_count") or 1)),
                   "via_rf": existing.via_rf or bool(row.get("via_rf"))}  # fmt: skip
        AprsMessage.objects.filter(pk=existing.pk).update(**changed)
        return False

    fields = {"watched_call": "", "to_user": None, "from_user": None}
    entry = None
    if kind == "message":
        entry = next((w for w, m in watched if m.matches(addressee)), None)
        if entry:
            fields["watched_call"] = entry["call"]
        for user, to, sent in folks:
            if fields["to_user"] is None and to.matches(addressee):
                fields["to_user"] = user
            if fields["from_user"] is None and sent.matches(source):
                fields["from_user"] = user
        if not (entry or fields["to_user"] or fields["from_user"]):
            return False  # nobody here asks for it (settings changed meanwhile)
    else:
        if not cfg["bulletins"]["on"] or not bulletin_wanted(addressee, cfg):
            return False
    bid, group = bulletin_parts(addressee) if kind == "bulletin" else ("", "")
    message = AprsMessage.objects.create(
        monitor_id=monitor_id, kind=kind, source=source, addressee=addressee,
        text=str(row.get("text", ""))[:200], msgno=str(row.get("msgno", ""))[:5],
        bulletin_id=bid, group=group, via_rf=bool(row.get("via_rf")),
        igate=str(row.get("igate", ""))[:9], first_heard=first, last_heard=last,
        heard_count=max(1, int(row.get("heard_count") or 1)), **fields,
    )  # fmt: skip
    _post(message, entry, cfg)
    return True


# --- Slack -------------------------------------------------------------------------------------


def _esc(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _heard(message):
    return f"RF via {message.igate}" if message.via_rf and message.igate else (
        "RF" if message.via_rf else "internet only")  # fmt: skip


def slack_text(message):
    what = "bulletin" if message.kind == "bulletin" else "message"
    return (
        f"📻 APRS {what} {_esc(message.source)} → {_esc(message.addressee)}: "
        f"{_esc(message.text)} _(via APRS, {_heard(message)})_"
    )


def _bot():
    """The Slack bot, or None (webhook delivery can't choose a channel or send DMs)."""
    from apps.core.crypto import SecretUnavailable, decrypt
    from apps.slack import relay
    from apps.slack.models import DeliveryMethod

    cfg = relay._config()
    if cfg.delivery_method != DeliveryMethod.BOT:
        return None
    try:
        token = decrypt(cfg.bot_token_encrypted)
    except SecretUnavailable:
        return None
    return relay.make_bot(token) if token else None


def _send(bot, channel, text):
    from apps.slack.delivery import DeliveryError

    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    try:
        bot.post(channel, text, blocks)
    except DeliveryError:
        logger.warning("APRS Slack post to %s failed", channel, exc_info=True)


def _post(message, entry, cfg):
    targets = []
    if entry and entry["slack_channel"]:
        targets.append(entry["slack_channel"])
    if message.kind == "bulletin" and cfg["bulletins"]["slack_channel"]:
        targets.append(cfg["bulletins"]["slack_channel"])
    if message.to_user_id and message.to_user.slack_user_id:
        targets.append(message.to_user.slack_user_id)  # a direct message from the app
    if not targets:
        return
    bot = _bot()
    if bot is None:
        return
    text = slack_text(message)
    for channel in dict.fromkeys(targets):
        _send(bot, channel, text)


def emergencies(cfg=None):
    """Mic-E Emergency / Priority stations in the area: one Slack post per station an hour,
    when Config → APRS → Mic-E emergency says so (FR-173). Returns how many were posted."""
    cfg = cfg or config.get()
    if cfg["emergency"] != "highlight_slack" or not cfg["emergency_channel"]:
        return 0
    try:
        data = client.get("/v1/emergencies") or {}
    except client.MonitorUnavailable:
        return 0
    bot = _bot()
    if bot is None:
        return 0
    r = _redis()
    posted = 0
    for s in data.get("stations") or []:
        call = str(s.get("callsign", ""))[:9]
        if not call or not r.set(EMERGENCY_KEY.format(call), "1", nx=True, ex=EMERGENCY_EVERY):
            continue
        where = f"{s.get('lat')}, {s.get('lon')}"
        link = f"https://aprs.fi/#!call=a%2F{call}"
        text = (
            f"🚨 APRS Mic-E *{_esc(str(s.get('mice_status', 'Emergency')).upper())}* from "
            f"{_esc(call)} at {where} — <{link}|aprs.fi> "
            f"_(via APRS, {'RF' if s.get('via_rf') else 'internet only'}; unverified)_"
        )
        _send(bot, cfg["emergency_channel"], text)
        posted += 1
    return posted


# --- who sees what -----------------------------------------------------------------------------


def watched_for(user, cfg=None):
    """The watched callsigns whose messages this person may see."""
    from apps.accounts import approval
    from apps.accounts.suspension import is_admin

    cfg = cfg or config.get()
    if not getattr(user, "is_authenticated", False) or not user.is_approved:
        return []
    from apps.accounts.roles import names as role_names

    names = set(role_names(user))
    admin = is_admin(user)
    manager = admin or approval.NET_MANAGER_ROLE in names
    ncs = manager or approval.NET_CONTROL_ROLE in names
    allowed = {"admins": admin, "net_managers": manager, "net_control": ncs, "registered": True}
    return [w["call"] for w in cfg["watched"] if allowed[w["audience"]]]


def visible(user, cfg=None):
    """The messages this person may see, as a Q (none if not approved)."""
    cfg = cfg or config.get()
    if not getattr(user, "is_authenticated", False) or not user.is_approved:
        return Q(pk__in=[])
    q = Q(to_user=user) | Q(from_user=user)
    calls = watched_for(user, cfg)
    if calls:
        q |= Q(watched_call__in=calls)
    if cfg["bulletins"]["on"] and cfg["bulletins"]["show"]:
        q |= Q(kind="bulletin")
    return q


def purge(now=None):
    """Delete what's past Config → APRS → Message retention (daily). Returns how many."""
    now = now or timezone.now()
    days = config.get()["message_days"]
    return AprsMessage.objects.filter(last_heard__lt=now - timedelta(days=days)).delete()[0]


def forget_user(user):
    """Account removal: their own messages go; a watched or bulletin copy stays, unowned."""
    AprsMessage.objects.filter(Q(to_user=user) | Q(from_user=user), watched_call="",
                               kind="message").delete()  # fmt: skip
    AprsMessage.objects.filter(to_user=user).update(to_user=None)
    AprsMessage.objects.filter(from_user=user).update(from_user=None)
