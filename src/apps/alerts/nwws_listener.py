"""The `nwws` service: stays logged in to NWWS-OI and feeds alerts to apps.alerts.nwws.

NWWS-OI is an XMPP chat room (nwws@conference.<server>) where every NWS text product is
posted as it's issued. This process joins the room with the login from Config → Polling,
keeps the products from the selected CWAs whose type is in nwws.PILS (warnings, watches
and advisories: every product type that carries VTEC), SPC's Mesoscale
Discussions (SWOMCD, any area: they're stored like the polled ones) and the text products in
nwws_text (LSR, HWO, FTM, PNS from the selected CWAs; the National Water Center's AHD),
ingests each one on a worker thread (the Django ORM is synchronous) and posts alerts to
Slack itself, on a small pool of its own threads, rather than queueing them behind the
Celery worker's polls. A post that
fails (Slack down, rate limit) is handed to the worker's relay queue, which retries it.

It never stops on its own: while switched off or without a login it idles and re-reads the
config every minute; a dropped connection reconnects with back-off; a rejected login (wrong
or expired account) waits 15 minutes before trying again, so the NWS doesn't lock it out.
Status goes to the Status page as the "nwws" feed. api.weather.gov keeps polling regardless,
so nothing is lost while this is down.
"""

import asyncio
import hashlib
import logging
import secrets
from concurrent.futures import ThreadPoolExecutor

from django.db import close_old_connections
from django.utils import timezone

from apps.core import status

logger = logging.getLogger(__name__)

FEED = "nwws"
CONFIG_CHECK_SECONDS = 60
SILENCE_SECONDS = 300  # products flow constantly; this long without one means a dead link
AUTH_FAILED_WAIT = 900
NS = "nwws-oi"


def _load_config():
    """(enabled, username, password, server, fingerprint) from Config → Polling → NWWS-OI."""
    from apps.core.crypto import SecretUnavailable, decrypt

    from .models import NwwsConfig

    close_old_connections()
    from apps.core import conf

    conf.load()  # Config → Site settings (the NWS User-Agent and addresses)
    config = NwwsConfig.get()
    try:
        password = decrypt(config.password_encrypted)
    except SecretUnavailable:
        password = ""
    fingerprint = hashlib.sha256(
        f"{config.is_enabled}|{config.username}|{config.server}|{password}".encode()
    ).hexdigest()
    return config.is_enabled, config.username.strip(), password, config.server.strip(), fingerprint


def _selected():
    from .models import Office

    close_old_connections()
    return set(Office.objects.filter(is_selected=True).values_list("code", flat=True))


def _set_status(ok, detail):
    try:
        status.set_feed(FEED, ok, detail)
    except Exception:
        logger.warning("Could not write NWWS status", exc_info=True)


def _handle(text, meta):
    """Ingest thread: store one product. Returns (alert ids changed, text_first)."""
    from .models import NwwsConfig
    from .nws import NWSClient, NWSNotConfigured
    from .nwws import ingest_product

    close_old_connections()
    try:
        client = NWSClient()  # only needed for zone shapes of a segment without a polygon
    except NWSNotConfigured:
        client = None
    changes = ingest_product(text, meta, client, now=timezone.now())
    return [change.alert_id for change in changes], NwwsConfig.get().text_first


MD_AWIPS = "SWOMCD"


def _handle_md(text):
    """Ingest thread: store one Mesoscale Discussion. Returns its new id, or None."""
    from . import spc
    from .nws import NWSClient, NWSNotConfigured
    from .nwws import normalize

    close_old_connections()
    try:
        nws = NWSClient()
    except NWSNotConfigured:
        return None
    boundaries = spc.ensure_office_boundaries(nws)
    if not boundaries:
        return None
    return spc.store_md_text(normalize(text), boundaries, now=timezone.now())


def _handle_text(text, meta):
    """Ingest thread: store one text product (nwws_text), then queue what a poll would."""
    from apps.slack.models import RelayStream
    from apps.slack.tasks import relay_storm_report, relay_text_product

    from . import nwws_text

    close_old_connections()
    kind, payload = nwws_text.store(text, meta, now=timezone.now())
    if kind == "lsr":
        for change in payload:
            relay_storm_report.delay(change.report_id, corrected=change.corrected)
        return f"{len(payload)} storm report change(s)"
    if kind == "text":
        stream = RelayStream.objects.filter(code=RelayStream.Code.ALERTS).first()
        if payload.product_type in (stream.product_types if stream else []):
            relay_text_product.delay(payload.id)
        return f"{payload.product_type} stored"
    return "AHD stored" if kind == "ahd" else None


def _post(alert_id, text_first):
    """Relay thread: post straight to Slack; on failure leave it to the worker's retries."""
    from apps.slack import relay
    from apps.slack.delivery import DeliveryError
    from apps.slack.tasks import relay_alert

    close_old_connections()
    try:
        action = relay.relay_alert(alert_id, text_first=text_first)
        logger.info("NWWS-OI: alert %s relayed (%s)", alert_id, action)
    except DeliveryError as exc:
        logger.warning("NWWS-OI: Slack post for alert %s failed (%s); queued", alert_id, exc)
        relay_alert.apply_async((alert_id,), countdown=exc.retry_after or 2)
    except Exception:
        logger.exception("NWWS-OI: Slack post for alert %s failed; queued", alert_id)
        relay_alert.delay(alert_id)
    finally:
        close_old_connections()


class Listener:
    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nwws")
        # Posts run apart from ingest so drawing one map doesn't hold up the next product.
        self.relay_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="nwws-relay")
        self.selected = set()
        self.last_product = None
        self.taken = 0

    async def run_forever(self):
        loop = asyncio.get_running_loop()
        while True:
            try:
                enabled, user, password, server, fingerprint = await loop.run_in_executor(
                    self.executor, _load_config
                )
            except Exception:
                logger.exception("Could not read the NWWS-OI config")
                await asyncio.sleep(CONFIG_CHECK_SECONDS)
                continue
            if not enabled:
                _set_status(True, "Off (Config → Polling → NWWS-OI); api.weather.gov only")
                await asyncio.sleep(CONFIG_CHECK_SECONDS)
                continue
            if not (user and password and server):
                _set_status(False, "On, but no username/password saved; api.weather.gov only")
                await asyncio.sleep(CONFIG_CHECK_SECONDS)
                continue
            wait = await self.session(user, password, server, fingerprint)
            await self.pause(wait, fingerprint)

    async def pause(self, seconds, fingerprint):
        """Wait before reconnecting, but go at once when the settings change (e.g. a
        corrected password after a rejected login)."""
        loop = asyncio.get_running_loop()
        remaining = seconds
        while remaining > 0:
            step = min(15, remaining)
            await asyncio.sleep(step)
            remaining -= step
            try:
                current = (await loop.run_in_executor(self.executor, _load_config))[4]
            except Exception:
                logger.warning("NWWS-OI config check failed", exc_info=True)
                continue
            if current != fingerprint:
                return

    async def session(self, user, password, server, fingerprint):
        """One connection, until it drops or the config changes. Returns seconds to wait."""
        import slixmpp

        loop = asyncio.get_running_loop()
        self.selected = await loop.run_in_executor(self.executor, _selected)
        done = asyncio.Event()
        outcome = {"wait": 30, "why": "disconnected"}
        jid = f"{user}@{server}"
        room = f"nwws@conference.{server}"
        nick = f"{user}-sss-{secrets.token_hex(2)}"  # unique per connection
        xmpp = slixmpp.ClientXMPP(jid, password)
        # NWWS-OI speaks STARTTLS on 5222; a direct-TLS attempt there fails the handshake.
        xmpp.enable_direct_tls = False
        xmpp.enable_plaintext = False
        xmpp.enable_starttls = True
        xmpp.register_plugin("xep_0030")
        xmpp.register_plugin("xep_0045")
        xmpp.register_plugin("xep_0199", {"keepalive": True, "interval": 60, "timeout": 30})

        async def on_start(_event):
            xmpp.send_presence()
            try:
                await xmpp.plugin["xep_0045"].join_muc_wait(room, nick, maxstanzas=0, timeout=60)
            except Exception as exc:
                outcome.update(wait=60, why=f"could not join the NWWS room: {exc}")
                xmpp.disconnect()
                return
            self.last_product = timezone.now()
            _set_status(True, f"Connected to {server}; waiting for products")
            logger.info("NWWS-OI: joined %s as %s", room, nick)

        def on_failed_auth(_event):
            outcome.update(
                wait=AUTH_FAILED_WAIT,
                why="login rejected: check the username/password in Config → Polling → NWWS-OI "
                "(NWWS accounts can expire if unused; the NWS can renew them)",
            )
            xmpp.disconnect()

        def on_disconnected(_event):
            done.set()

        def on_connection_failed(error):
            outcome.update(wait=60, why=f"can't reach {server}: {error}")
            xmpp.cancel_connection_attempt()
            done.set()

        def on_message(msg):
            x = msg.xml.find(f"{{{NS}}}x")
            if x is None:
                return
            self.last_product = timezone.now()
            awips = (x.get("awipsid") or "").upper()
            from .nwws import PILS

            if awips == MD_AWIPS:
                future = loop.run_in_executor(self.executor, _handle_md, x.text or "")
                future.add_done_callback(self._md_done)
                return
            from .nwws_text import taken

            if taken(awips, self.selected):
                meta = {k: x.get(k) for k in ("awipsid", "issue", "id", "cccc", "ttaaii")}
                future = loop.run_in_executor(self.executor, _handle_text, x.text or "", meta)
                future.add_done_callback(lambda f, a=awips: self._text_done(f, a))
                return
            if awips[:3] not in PILS or awips[3:] not in self.selected:
                return
            meta = {k: x.get(k) for k in ("awipsid", "issue", "id", "cccc", "ttaaii")}
            future = loop.run_in_executor(self.executor, _handle, x.text or "", meta)
            future.add_done_callback(lambda f, a=awips: self._done(f, a))

        xmpp.add_event_handler("session_start", on_start)
        xmpp.add_event_handler("failed_auth", on_failed_auth)
        xmpp.add_event_handler("disconnected", on_disconnected)
        xmpp.add_event_handler("connection_failed", on_connection_failed)
        xmpp.add_event_handler("groupchat_message", on_message)

        _set_status(True, f"Connecting to {server}…")
        self.last_product = None
        xmpp.connect(host=server, port=5222)
        self._started, self.taken = None, 0
        watchdog = asyncio.create_task(self.watch(xmpp, fingerprint, outcome))
        try:
            await done.wait()
        finally:
            watchdog.cancel()
            try:
                xmpp.abort()
            except Exception:
                logger.debug("NWWS-OI abort failed", exc_info=True)
        _set_status(False, f"NWWS-OI {outcome['why']}; api.weather.gov still polling")
        logger.warning("NWWS-OI %s; retrying in %ss", outcome["why"], outcome["wait"])
        return outcome["wait"]

    async def watch(self, xmpp, fingerprint, outcome):
        """Every minute: refresh the CWA list, reconnect on config change or silence."""
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(CONFIG_CHECK_SECONDS)
            try:
                self.selected = await loop.run_in_executor(self.executor, _selected)
                current = (await loop.run_in_executor(self.executor, _load_config))[4]
            except Exception:
                logger.exception("NWWS-OI config check failed")
                continue
            if current != fingerprint:
                outcome.update(wait=1, why="settings changed; reconnecting")
                xmpp.disconnect()
                return
            started = getattr(self, "_started", None) or timezone.now()
            self._started = started
            if self.last_product is None:
                if (timezone.now() - started).total_seconds() > 2 * CONFIG_CHECK_SECONDS:
                    outcome.update(wait=60, why="no session after 2 minutes; retrying")
                    xmpp.disconnect()
                    return
                continue
            quiet = (timezone.now() - self.last_product).total_seconds()
            if quiet > SILENCE_SECONDS:
                outcome.update(wait=5, why=f"silent for {int(quiet)}s; reconnecting")
                xmpp.disconnect()
                return
            _set_status(
                True,
                f"Connected to NWWS-OI; products arriving (last {int(quiet)}s ago); "
                f"{self.taken} alert message(s) from your CWAs since connecting",
            )

    def _done(self, future, awips):
        try:
            alert_ids, text_first = future.result()
        except Exception:
            logger.exception("NWWS product %s failed", awips)
            return
        alert_ids = list(dict.fromkeys(alert_ids))
        for alert_id in alert_ids:
            self.relay_executor.submit(_post, alert_id, text_first)
        if alert_ids:
            self.taken += len(alert_ids)
            logger.info("NWWS-OI %s: %s alert change(s) going to Slack", awips, len(alert_ids))

    def _text_done(self, future, awips):
        try:
            outcome = future.result()
        except Exception:
            logger.exception("NWWS %s failed", awips)
            return
        if outcome:
            logger.info("NWWS-OI %s: %s", awips, outcome)

    def _md_done(self, future):
        try:
            product_id = future.result()
        except Exception:
            logger.exception("NWWS SWOMCD failed")
            return
        if product_id:
            from apps.slack.tasks import relay_spc_product

            relay_spc_product.delay(product_id)
            logger.info("NWWS-OI SWOMCD: MD stored (product %s), going to Slack", product_id)


def run():
    asyncio.run(Listener().run_forever())
