"""First-install setup (owner request 2026-12-27): a one-time code, then the wizard.

On a new install (no superuser yet) the `migrate` service makes a setup code, writes it to
the keys volume (setup-code, readable only by the app) and prints it in the log; the admin
service prints it again as it starts. The database keeps only a keyed hash of it. The
wizard (Config → Setup, apps.core.setup_views, admin service only) asks for it first; wrong
codes are rate-limited. When the wizard finishes, the hash is cleared, so the code can't be
used again, and the next `migrate` deletes the file. Until then the public site shows
"Setup in progress" and the admin site sends everything to the wizard.

An install that already has a superuser (dev, QA, or a CI bootstrap from DJANGO_SUPERUSER_*)
is marked set up without a code. A signed-in superuser can run the wizard again later,
after re-entering their password; no code then.

State: core_site_setting "setup.state" = {completed_at, completed_by, code_hash,
code_issued_at}.
"""

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from spotter import keyfiles

KEY = "setup.state"
CODE_FILE = "setup-code"
CODE_TTL = timedelta(hours=24)  # a code older than this is replaced at the next start
# Crockford's base32: no I, L, O or U, so it reads aloud and copies cleanly.
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
GROUPS, GROUP_LEN = 5, 5  # 25 characters, 125 bits

# Wrong codes: per visitor address and for the whole site, per hour.
MAX_TRIES_PER_IP = 10
MAX_TRIES_TOTAL = 50

_done_cache = {"done": False}


def _read():
    from .models import SiteSetting

    row = SiteSetting.objects.filter(key=KEY).first()
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def _write(state, user=None):
    from .models import SiteSetting

    SiteSetting.objects.update_or_create(
        key=KEY,
        defaults={
            "value": state,
            "updated_by": user,
            "description": "First-install setup: when it was finished, and the current "
            "one-time code's keyed hash (never the code). Clearing completed_at reopens "
            "the wizard for a code.",
        },
    )


def is_complete():
    """Has first-install setup been finished? Cached once it has (it never un-finishes on
    its own; a DBA clearing it takes effect at the next restart)."""
    if _done_cache["done"] or not getattr(settings, "SETUP_GATE", True):
        return True
    try:
        done = bool(_read().get("completed_at"))
    except Exception:  # noqa: BLE001  before migrations: don't block anything
        return True
    _done_cache["done"] = done
    return done


def _hash(code):
    normal = normalize(code)
    return hmac.new(settings.SECRET_KEY.encode(), normal.encode(), hashlib.sha256).hexdigest()


def normalize(code):
    """What was typed -> the canonical code: case, spaces and dashes don't matter, and
    the letters people confuse with digits count as those digits."""
    text = (code or "").upper().replace("-", "").replace(" ", "")
    return text.translate(str.maketrans({"O": "0", "I": "1", "L": "1"}))


def _new_code():
    raw = "".join(secrets.choice(ALPHABET) for _ in range(GROUPS * GROUP_LEN))
    return "-".join(raw[i : i + GROUP_LEN] for i in range(0, len(raw), GROUP_LEN))


def banner(code):
    line = "=" * 64
    return "\n".join(
        [
            line,
            "  FIRST-TIME SETUP",
            f"  Setup code: {code}",
            "  Open the admin site's /setup/ page and enter this code. It works once, and",
            "  stops working when setup is finished. It's also in the stack's keys volume",
            "  (setup-code), readable only by the app.",
            line,
        ]
    )


def prepare(say=print, now=None):
    """`migrate`: finish quietly for an install that's already set up; otherwise make sure a
    current setup code exists and show it."""
    from django.contrib.auth import get_user_model

    now = now or timezone.now()
    state = _read()
    if state.get("completed_at"):
        _remove_code_file()
        return None
    if get_user_model().objects.filter(is_superuser=True).exists():
        state.update(completed_at=now.isoformat(), completed_by="existing install", code_hash="")
        _write(state)
        _remove_code_file()
        say("setup: an administrator account exists; first-time setup isn't needed.")
        return None
    code = keyfiles.read(CODE_FILE)
    issued = parse_datetime(state.get("code_issued_at") or "")
    if not (code and state.get("code_hash") == _hash(code) and issued and now - issued < CODE_TTL):
        code = _new_code()
        try:
            keyfiles.replace(CODE_FILE, code)
        except OSError:  # no keys volume (a stack without the `keys` service): log only
            say("setup: couldn't save the code in the keys volume; it's only in this log.")
        state.update(code_hash=_hash(code), code_issued_at=now.isoformat())
        _write(state)
    say(banner(code))
    return code


def show(say=print):
    """The admin service, as it starts: repeat the code while setup is open."""
    if is_complete():
        return
    code = keyfiles.read(CODE_FILE)
    if code and _read().get("code_hash") == _hash(code):
        say(banner(code))


def _remove_code_file():
    try:
        keyfiles.path(CODE_FILE).unlink(missing_ok=True)
    except OSError:  # read-only here; the next `migrate` removes it
        pass


def code_token():
    """Changes whenever a new code is issued or setup finishes: a session that entered an
    old code is no longer let in."""
    state = _read()
    if state.get("completed_at") or not state.get("code_hash"):
        return None
    return hashlib.sha256(
        f"{state['code_hash']}|{state.get('code_issued_at')}".encode()
    ).hexdigest()


def _counter(name):
    from django.core.cache import cache

    key = f"setup:tries:{name}"
    cache.add(key, 0, 3600)
    try:
        return cache.incr(key)
    except ValueError:
        cache.set(key, 1, 3600)
        return 1


def _tries(name):
    from django.core.cache import cache

    return cache.get(f"setup:tries:{name}") or 0


def check_code(code, ip):
    """(ok, message). Wrong codes count against the address and the site; over the limit,
    even the right code is refused until the hour is up."""
    from . import limits

    if _tries(f"ip:{ip}") >= MAX_TRIES_PER_IP or _tries("all") >= MAX_TRIES_TOTAL:
        limits.site_hit("setup code")
        return False, "Too many wrong codes. Try again in an hour."
    state = _read()
    expected = state.get("code_hash") or ""
    if not expected or state.get("completed_at"):
        return False, "Setup is already finished."
    if hmac.compare_digest(expected, _hash(code)):
        return True, ""
    _counter(f"ip:{ip}")
    _counter("all")
    return False, "That isn't the setup code. Check the migrate or admin service's log."


def complete(user, now=None):
    now = now or timezone.now()
    state = _read()
    state.update(
        completed_at=now.isoformat(),
        completed_by=user.get_username() if user else "",
        code_hash="",
        code_issued_at="",
    )
    _write(state, user)
    _done_cache["done"] = True
    _remove_code_file()


def reopen():
    """Tests and DBAs: make the install need setup again (a new code at the next migrate)."""
    state = _read()
    state.update(completed_at="", completed_by="")
    _write(state)
    _done_cache["done"] = False
