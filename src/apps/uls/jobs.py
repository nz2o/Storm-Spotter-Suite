"""The ULS refresh and geocoding jobs (FR-24 to FR-26), with a record of each run.

tick() runs every hour while the sync is on, for each service that's on (amateur, and GMRS
if chosen; a service turned off has its licenses removed):
- the full file when none has been loaded yet, or the last one is older than Config's
  period (weekly by default) and the FCC has a newer one;
- then the daily change files published since the last file applied (after a full load,
  those newer than it, so the data never steps back to the weekly file's date);
- then geocoding of whatever is due, for up to 20 minutes (the next tick carries on).

Only one runs at a time (a Redis lock). A run that does nothing leaves no record.
"""

import logging
import threading
from datetime import UTC, datetime, timedelta

import redis
from django.conf import settings
from django.utils import timezone

from . import config, fcc, geocode, load
from .models import License, Run

logger = logging.getLogger(__name__)

# The FCC publishes its files once a day: daily change files about 13:00 UTC, the weekly full
# files on Sundays about 14:00-15:00 UTC. So the scheduled job asks the FCC once a day, at the
# first hourly run after CHECK_HOUR_UTC, not every hour (owner, 2026-12-17: it updates daily
# and rate-limits). Until a service's first full file is in, and after a failed check, it
# asks hourly. "Run now" always asks.
CHECK_HOUR_UTC = 16
LOCK = "sss:uls:lock"
# The job lock lasts this long and is renewed as work goes on, so a worker stopped mid-run
# (a restart or deploy) holds things up for at most this long, not hours.
LOCK_SECONDS = 30 * 60
# While a job runs, a thread renews its lock this often, so even one long step (the full
# file's load is a single transaction of many minutes) never outlives the lock.
HEARTBEAT_SECONDS = 5 * 60
KEEP_RUNS = 300


class Busy(Exception):
    pass


class Stopped(Exception):
    """An administrator pressed Stop: the run ends after the batch it's on."""


# Stop (owner request 2026-12-17): a flag the running job checks between batches and files.
STOP = "sss:uls:stop"
# Loading boundaries has a lock of its own, so a long geocoding run doesn't block it; so does
# loading the local TIGER geocoder's data (hours for a big state), with its own Stop flag.
AREAS_LOCK = "sss:uls:areas-lock"
TIGER_LOCK = "sss:uls:tiger-lock"
LOOKUP_LOCK = "sss:uls:lookup-lock"  # manual lookups from Address problems: one at a time
TIGER_STOP = "sss:uls:tiger-stop"
# The run kinds each separate lock covers; the main lock covers the rest.
OWN_LOCK_KINDS = {
    AREAS_LOCK: [Run.Kind.AREAS],
    TIGER_LOCK: [Run.Kind.TIGER],
    LOOKUP_LOCK: [Run.Kind.LOOKUP],
}
SEPARATE_KINDS = [k for kinds in OWN_LOCK_KINDS.values() for k in kinds]


def _runs_under(key):
    """Runs of the kinds this lock covers."""
    if key in OWN_LOCK_KINDS:
        return Run.objects.filter(kind__in=OWN_LOCK_KINDS[key])
    return Run.objects.exclude(kind__in=SEPARATE_KINDS)


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=5)


_current = None  # the lock this process holds, so long work can renew it


class _Lock:
    def __init__(self, key=LOCK):
        self.key = key

    def __enter__(self):
        global _current
        self.client = _redis()
        if not self.client.set(self.key, "1", nx=True, ex=LOCK_SECONDS):
            raise Busy("A ULS job is already running.")
        _current = self
        self._done = threading.Event()
        self._beat = threading.Thread(target=self._heartbeat, name="uls-lock", daemon=True)
        self._beat.start()
        reap_interrupted(self.key)
        if self.key == LOCK:
            clear_stop()  # an old Stop doesn't stop the next run
        return self

    def _heartbeat(self):
        while not self._done.wait(HEARTBEAT_SECONDS):
            self.renew()

    def renew(self):
        try:
            self.client.expire(self.key, LOCK_SECONDS)
        except redis.RedisError:
            pass

    def __exit__(self, *exc):
        global _current
        _current = None
        self._done.set()
        try:
            self.client.delete(self.key)
        except redis.RedisError:
            pass


def _renew():
    if _current is not None:
        _current.renew()


def reap_interrupted(key=LOCK):
    """Runs still marked running when nothing holds their lock were cut off (the worker was
    stopped mid-run, by a restart or a deploy): say so, rather than "running" for ever.
    Called with the lock just taken, so no other run of that kind is going."""
    query = _runs_under(key).filter(status=Run.Status.RUNNING)
    for run in query:
        run.status = Run.Status.FAILED
        run.finished_at = run.finished_at or timezone.now()
        run.error = (
            "Interrupted: the worker stopped before this run finished (a restart or deploy). "
            "What it did is kept; the next run carries on."
        )
        run.save(update_fields=["status", "finished_at", "error"])


def running(key=LOCK):
    try:
        return bool(_redis().exists(key))
    except redis.RedisError:
        return False


def request_stop(by=None, key=STOP):
    """Ask the running job to stop after the batch it's on (an hour's notice at most)."""
    try:
        _redis().set(key, getattr(by, "username", "") or "an administrator", ex=3600)
    except redis.RedisError:
        pass


def stop_requested(key=STOP):
    try:
        return _redis().get(key)
    except redis.RedisError:
        return None


def clear_stop(key=STOP):
    try:
        _redis().delete(key)
    except redis.RedisError:
        pass


def _check_stop():
    if stop_requested():
        raise Stopped


def release(by=None, key=LOCK):
    """For a job whose worker is gone (it isn't renewing its lock): free the lock and mark its
    run stopped, so runs can start again. A worker that's actually still going also sees
    the Stop flag and ends at its next batch."""
    request_stop(by, TIGER_STOP if key == TIGER_LOCK else STOP)
    who = getattr(by, "username", "") or "an administrator"
    try:
        _redis().delete(key)
    except redis.RedisError:
        pass
    for run in _runs_under(key).filter(status=Run.Status.RUNNING):
        run.status = Run.Status.FAILED
        run.finished_at = timezone.now()
        run.error = f"Released by {who}: the job was stopped and its lock freed."
        run.save(update_fields=["status", "finished_at", "error"])


def _when(text):
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _record(kind, source="", by=None, service="", started=None):
    return Run.objects.create(
        kind=kind,
        service=service,
        started_at=started or timezone.now(),
        source=source,
        started_by=by,
    )


def _finish(run, status, counts=None, error=""):
    run.status = status
    run.finished_at = timezone.now()
    run.counts = counts or {}
    run.error = error[:2000]
    run.save(update_fields=["status", "finished_at", "counts", "error"])
    stale = Run.objects.order_by("-started_at").values_list("pk", flat=True)[KEEP_RUNS:]
    Run.objects.filter(pk__in=list(stale)).delete()


def _apply(url, full, kind, by, service, newer_than=None):
    """Download and load one file. With newer_than, a file that isn't newer (not published
    yet) is dropped unread and leaves no run record: returns (None, None)."""
    name = url.rsplit("/", 1)[-1]
    started = timezone.now()
    try:
        fileobj, modified = fcc.download(url)
    except fcc.FccError as exc:
        _finish(_record(kind, name, by, service, started), Run.Status.FAILED, error=str(exc))
        raise
    with fileobj:
        if newer_than is not None and modified is not None and modified <= newer_than:
            return None, None
        run = _record(kind, name, by, service, started)
        try:
            counts = load.load(fcc.open_zip(fileobj, full=full), full=full, service=service)
        except (fcc.FccError, load.LoadError) as exc:
            _finish(run, Run.Status.FAILED, error=str(exc))
            raise
        except Exception as exc:
            _finish(run, Run.Status.FAILED, error=f"{type(exc).__name__}: {exc}")
            raise
    if modified:
        counts["file_modified"] = modified.isoformat()
    _finish(run, Run.Status.OK, counts)
    _renew()
    return modified, counts


def load_full(service="amateur", by=None, modified=None):
    """Download and load one service's full file. Returns its Last-Modified."""
    got, _counts = _apply(fcc.full_url(service), True, Run.Kind.FULL, by, service)
    modified = got or modified
    now = timezone.now()
    config.set_service_state(
        service,
        full_modified=(modified or now).isoformat(),
        full_loaded_at=now.isoformat(),
        daily_modified=(modified or now).isoformat(),
    )
    return modified


# The FCC names each daily file after the weekday it covers and posts it the next morning
# (l_am_mon on Tuesday). A week on, the name is reused, so more than this many days behind
# means files were missed: the full file is loaded instead.
MAX_DAILY_GAP = 6


def daily_files(since, now=None):
    """The daily files posted after `since` (the last file applied), oldest first, by
    weekday name: worked out from the dates, so nothing is asked of the FCC to find them.
    None if it's too far behind for daily files."""
    now = now or timezone.now()
    first = since.astimezone(UTC).date() + timedelta(days=1)
    last = now.astimezone(UTC).date()
    if (last - first).days + 1 > MAX_DAILY_GAP:
        return None
    out = []
    day = first
    while day <= last:
        out.append(fcc.DAYS[(day - timedelta(days=1)).weekday()])
        day += timedelta(days=1)
    return out


def apply_daily(service="amateur", by=None, catch_up=True):
    """Apply one service's daily change files posted since the last file applied, oldest
    first: one download per new file, no separate checks (owner, 2026-12-17: one request a
    day per file). A file not posted yet is dropped unread and the rest wait for tomorrow.
    Too far behind, the full file is loaded instead. Returns how many were applied."""
    st = config.service_state(service)
    since = _when(st.get("daily_modified")) or _when(st.get("full_modified"))
    if since is None:
        return 0
    days = daily_files(since)
    if days is None:
        if not catch_up:
            return 0
        load_full(service, by=by, modified=None)
        return apply_daily(service, by=by, catch_up=False)
    applied = 0
    for day in days:
        _check_stop()
        modified, counts = _apply(
            fcc.daily_url(day, service), False, Run.Kind.DAILY, by, service, newer_than=since
        )
        if counts is None:
            break  # not posted yet: later ones can't be either
        if modified is not None:
            since = modified
            config.set_service_state(service, daily_modified=modified.isoformat())
        applied += 1
    return applied


def last_publish(now=None):
    """The most recent CHECK_HOUR_UTC: checks since then have seen today's files."""
    now = now or timezone.now()
    mark = now.astimezone(UTC).replace(hour=CHECK_HOUR_UTC, minute=0, second=0, microsecond=0)
    return mark if mark <= now else mark - timedelta(days=1)


def check_due(service, now=None):
    st = config.service_state(service)
    if not st.get("full_loaded_at"):
        return True
    checked = _when(st.get("checked_at"))
    return checked is None or checked < last_publish(now)


def refresh_service(service, cfg, force_full=False, by=None, scheduled=False):
    """One service's download: its full file if due (and newer), then newer daily files.
    Scheduled, it asks the FCC only once a day (check_due)."""
    if scheduled and not force_full and not check_due(service):
        return
    st = config.service_state(service)
    loaded_at = _when(st.get("full_loaded_at"))
    due = (
        force_full
        or loaded_at is None
        or (timezone.now() - loaded_at >= timedelta(days=cfg["full_every"]))
    )
    if due:
        modified = fcc.last_modified(fcc.full_url(service))
        held = _when(st.get("full_modified"))
        if force_full or held is None or modified is None or modified > held:
            load_full(service, by=by, modified=modified)
    if cfg["daily"]:
        # Daily files newer than the full file just loaded come on top of it at once, so
        # the data never goes back to the (older) weekly file's state, even for an hour.
        apply_daily(service, by=by)
    config.set_service_state(service, checked_at=timezone.now().isoformat())


def purge(service):
    """A service turned off: its licenses go (its fixes and the geocode cache stay)."""
    from .models import Inactive

    removed, _ = License.objects.filter(service=service).delete()
    Inactive.objects.filter(service=service).delete()
    config.set_state(**{service: {}})
    return removed


def refresh(cfg=None, force_full=False, by=None, scheduled=False):
    """The download part of a tick, for each service that's on; a service turned off has
    its licenses removed. One service failing doesn't stop the other."""
    cfg = cfg or config.get()
    failed = None
    for service in fcc.SERVICES:
        if service not in config.services(cfg):
            if License.objects.filter(service=service).exists():
                purge(service)
            continue
        _check_stop()
        if scheduled and cfg["fetch"] == "manual":
            continue  # files are uploaded by hand (load_file)
        try:
            refresh_service(service, cfg, force_full=force_full, by=by, scheduled=scheduled)
        except (fcc.FccError, load.LoadError) as exc:
            failed = exc
    if failed is not None:
        raise failed


def notice_zip_centres():
    """The ZIP code centres are the fallback for addresses the geocoders can't place, and
    for PO boxes; they're loaded by the Census job (apps.core.tasks.census_check), not here.
    When they've been (re)loaded since we last looked, queue the licenses left unplaced, so
    they go to their ZIP centre. Returns how many were queued."""
    from apps.core import zipcodes

    from .models import License, Precision

    loaded = zipcodes.status().get("at")
    seen = _when(config.state().get("zip_centres_seen"))
    if loaded is None or (seen is not None and loaded <= seen):
        return 0
    queued = (
        License.objects.filter(precision=Precision.NONE)
        .exclude(geocode_source="override")
        .update(geocode_due=timezone.now())
    )
    config.set_state(zip_centres_seen=loaded.isoformat())
    return queued


def geocode_due(cfg=None, by=None, budget=None):
    """Geocode what's due; a run is recorded only if there was something to do."""
    cfg = cfg or config.get()
    budget = budget or cfg["geocode_minutes"] * 60
    if not cfg["geocode_all"] and not cfg["states"]:
        return None
    notice_zip_centres()
    now = timezone.now()
    if not (geocode.scope(cfg, now).exists() or geocode.fixes_due(cfg, now).exists()):
        return None
    run = _record(
        Run.Kind.GEOCODE, ", ".join(cfg["states"]) if not cfg["geocode_all"] else "All states", by
    )

    def progress(counts):
        # Visible on the Jobs panel while it runs (a slow Census batch isn't a stuck job),
        # and the lock is renewed.
        Run.objects.filter(pk=run.pk).update(counts=counts)
        _renew()

    try:
        counts, errors = geocode.run(
            budget_seconds=budget, cfg=cfg, progress=progress, should_stop=stop_requested
        )
    except Exception as exc:
        _finish(run, Run.Status.FAILED, error=f"{type(exc).__name__}: {exc}")
        raise
    who = stop_requested()
    if who:
        errors.append(f"Stopped by {who.decode() if isinstance(who, bytes) else who}")
    from . import boundaries

    counts["areas"] = boundaries.assign()  # the moved ones' counties and ZIP areas
    _finish(run, Run.Status.OK, counts, error="; ".join(dict.fromkeys(errors)))
    return counts


def load_areas(by=None):
    """Download and load the county and ZIP boundaries, then place every license in them."""
    from . import boundaries

    with _Lock(AREAS_LOCK):
        run = _record(Run.Kind.AREAS, "Census counties and ZIP codes", by)
        try:
            counts = {k: boundaries.download_and_load(k) for k in ("county", "zip")}
            _renew()
            counts["assigned"] = boundaries.assign()
        except boundaries.BoundaryError as exc:
            _finish(run, Run.Status.FAILED, error=str(exc))
            raise
        except Exception as exc:
            _finish(run, Run.Status.FAILED, error=f"{type(exc).__name__}: {exc}")
            raise
        _finish(run, Run.Status.OK, counts)
        return counts


def load_tiger(by=None, reload=False):
    """Load the local TIGER geocoder's data for the chosen states (owner request 2026-12-18):
    the nation tables if needed, then each state not loaded yet (or all, with reload). Stop
    takes effect between states; a stopped load carries on from there next time."""
    from . import tiger

    cfg = config.get()
    states = list(config.STATE_CODES) if cfg["geocode_all"] else list(cfg["states"])
    with _Lock(TIGER_LOCK):
        clear_stop(TIGER_STOP)
        label = ", ".join(states) if len(states) <= 8 else f"{len(states)} states"
        run = _record(Run.Kind.TIGER, f"TIGER/Line: {label}"[:120], by)

        def progress(counts):
            _renew()
            run.counts = counts
            run.save(update_fields=["counts"])

        try:
            out = tiger.load(states, by=by, reload=reload, progress=progress,
                             should_stop=lambda: bool(stop_requested(TIGER_STOP)))  # fmt: skip
        except tiger.TigerError as exc:
            _finish(run, Run.Status.FAILED, error=str(exc))
            raise
        except Exception as exc:
            _finish(run, Run.Status.FAILED, error=f"{type(exc).__name__}: {exc}")
            raise
        error = ""
        if out["stopped"]:
            who = stop_requested(TIGER_STOP)
            error = f"Stopped by {who.decode() if isinstance(who, bytes) else who}"
            clear_stop(TIGER_STOP)
        _finish(run, Run.Status.OK, out, error=error)
        if out["loaded"]:
            # Addresses in those states that Census missed (or that wait for TIGER): again.
            retry_for_tiger(out["loaded"])
        return out


def retry_for_tiger(states):
    """After a state loads: its not-found addresses and ZIP-centre placements become due, so
    the next geocoding run asks TIGER (cached misses there are forgotten)."""
    from .models import Geocode, Precision

    now = timezone.now()
    query = License.objects.filter(state__in=states, precision__in=[Precision.ZIP,
                                                                     Precision.NONE])  # fmt: skip
    query = query.exclude(geocode_source__in=["po_box", "override"])
    keys = list(query.exclude(norm_key=None).values_list("norm_key", flat=True).distinct())
    Geocode.objects.filter(norm_key__in=keys, location__isnull=True).delete()
    return query.update(geocode_due=now)


def tick():
    """Hourly (Celery beat): refresh, then geocode. Does nothing while the sync is off."""
    cfg = config.get()
    from . import upload

    upload.sweep()
    if not cfg["enabled"]:
        return
    try:
        with _Lock():
            try:
                refresh(cfg, scheduled=True)
            except (fcc.FccError, load.LoadError) as exc:
                logger.warning("ULS refresh failed: %s", exc)
            if not stop_requested():
                geocode_due(cfg)
    except Busy:
        logger.info("ULS tick skipped: a job is already running")
    except Stopped:
        logger.info("ULS tick stopped by an administrator")


def load_file(path, service, full, by=None, name=""):
    """Load a ULS zip uploaded by hand (apps.uls.upload) or given to uls_sync --file, as if
    it had been downloaded: recorded as a run, and the service's state moved on to the
    file's date, so the scheduled job doesn't load an older file over it. A daily file older
    than the data held is refused (it would undo later changes)."""
    from . import upload

    name = name or str(path).rsplit("/", 1)[-1]
    kind = Run.Kind.FULL if full else Run.Kind.DAILY
    with _Lock():
        run = _record(kind, f"{name} (loaded by hand)", by, service)
        try:
            with open(path, "rb") as fileobj:
                archive = fcc.open_zip(fileobj, full=full)
                upload.check(archive, service, full)
                made = upload.file_date(archive)
                st = config.service_state(service)
                held = _when(st.get("daily_modified")) or _when(st.get("full_modified"))
                if not full and not st.get("full_loaded_at"):
                    raise load.LoadError(
                        "Load the full file first: daily files only change what it holds."
                    )
                if not full and made and held and made <= held:
                    raise load.LoadError(
                        f"This daily file is from {timezone.localtime(made):%b %-d %H:%M}, "
                        "no newer than the data held: nothing was changed."
                    )
                counts = load.load(archive, full=full, service=service)
        except (fcc.FccError, load.LoadError) as exc:
            _finish(run, Run.Status.FAILED, error=str(exc))
            raise
        except Exception as exc:
            _finish(run, Run.Status.FAILED, error=f"{type(exc).__name__}: {exc}")
            raise
        made = made or timezone.now()
        counts["file_modified"] = made.isoformat()
        _finish(run, Run.Status.OK, counts)
        now = timezone.now().isoformat()
        if full:
            config.set_service_state(
                service,
                full_modified=made.isoformat(),
                full_loaded_at=now,
                daily_modified=made.isoformat(),
            )
        else:
            config.set_service_state(service, daily_modified=made.isoformat())
        return counts


def manual_lookup(raw_keys, provider, by=None):
    """Ticked Address problems sent to one geocoder (apps.uls.manual), recorded as a run."""
    from . import geocode, manual

    with _Lock(LOOKUP_LOCK):
        run = _record(Run.Kind.LOOKUP, manual.LABELS.get(provider, provider), by)
        try:
            counts = manual.look_up(raw_keys, provider)
        except (manual.ManualLookupError, geocode.GeocoderDown) as exc:
            _finish(run, Run.Status.FAILED, error=str(exc))
            return None
        except Exception as exc:
            _finish(run, Run.Status.FAILED, error=f"{type(exc).__name__}: {exc}")
            raise
        _finish(run, Run.Status.OK, counts)
        return counts


def run_now(kind, by=None):
    """An administrator's "Run now": full, daily or geocode, for every service that's on."""
    cfg = config.get()
    try:
        _run_now(kind, cfg, by)
    except Stopped:
        logger.info("ULS %s stopped by an administrator", kind)


def _run_now(kind, cfg, by):
    with _Lock():
        if kind == "full":
            refresh(cfg, force_full=True, by=by)
        elif kind == "daily":
            failed = None
            for service in config.services(cfg):
                try:
                    apply_daily(service, by=by)
                except (fcc.FccError, load.LoadError) as exc:
                    failed = exc
            if failed is not None:
                raise failed
        else:
            geocode_due(by=by)
