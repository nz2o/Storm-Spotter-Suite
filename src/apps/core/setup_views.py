"""The first-install wizard (owner request 2026-12-27), at /setup/ on the admin service.

Before setup is finished: the one-time code (apps.core.setup) lets a browser session in;
nothing else on the admin site works until the wizard is done, and the public site shows
"Setup in progress". After: a signed-in superuser can run it again, once they've proved it's
them again (good for 15 minutes): their password, or, for a Slack/Google/Microsoft sign-in,
signing in with it again (a sign-in in the last 5 minutes counts). No code then.

Steps, each saved as it's done: site addresses → first administrator → DBA login (optional)
→ email (optional) → NWS contact → a guide through the rest of Config (deep links) →
open the site. Settings go to Config → Site settings
(apps.core.conf), so they can be changed there later.
"""

import time
from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from . import conf, dbroles, setup, setup_guide, timezones

STEPS = [
    ("site", "Site addresses"),
    ("admin", "First administrator"),
    ("dba", "Database administrator"),
    ("email", "Email"),
    ("nws", "NWS contact"),
    *((g.slug, g.title) for g in setup_guide.GUIDE),
    ("finish", "Open the site"),
]
# Before "Open the site": the guide (apps.core.setup_guide), links to the Config pages that
# set the rest. During first install the wizard's own session (code, then the administrator
# it made) may use Config for it (SetupGateMiddleware). After, any signed-in superuser may
# read the guide with no re-entered password: it saves nothing.
GUIDE_STEPS = set(setup_guide.SLUGS)
REAUTH_SECONDS = 15 * 60
SESSION_TOKEN = "setup_token"  # noqa: S105  a session key name
SESSION_REAUTH = "setup_reauth_at"
FRESH_SIGNIN_SECONDS = 5 * 60


def _client_ip(request):
    from apps.accounts.policies import client_ip

    return client_ip(request) or "unknown"


def _allowed(request):
    """May this request use the wizard's steps? (Not the code or re-auth pages.)"""
    if not setup.is_complete():
        token = setup.code_token()
        return bool(token) and request.session.get(SESSION_TOKEN) == token
    if not (request.user.is_authenticated and request.user.is_superuser):
        return False
    at = request.session.get(SESSION_REAUTH) or 0
    return timezone.now().timestamp() - at < REAUTH_SECONDS


def _page(request, step, context=None, status=200):
    names = [s for s, _ in STEPS]
    context = {
        "steps": STEPS,
        "step": step,
        "step_label": dict(STEPS).get(step, ""),
        "step_index": names.index(step) + 1 if step in names else 0,
        "rerun": setup.is_complete(),
        "guide_keys": GUIDE_STEPS,
        **(context or {}),
    }
    template = "guide" if step in setup_guide.BY_SLUG else step
    response = render(request, f"setup/{template}.html", context, status=status)
    response["Cache-Control"] = "no-store"
    # same-origin, not no-referrer: every step is a form post, and over HTTPS Django's CSRF
    # check needs the browser's Referer (or a real Origin; no-referrer makes it "null").
    # Nothing secret is in these URLs, and other sites still get no Referer.
    response["Referrer-Policy"] = "same-origin"
    return response


def _next(step):
    names = [s for s, _ in STEPS]
    return redirect("setup-step", step=names[names.index(step) + 1])


@never_cache
def start(request):
    if _allowed(request):
        return redirect("setup-step", step="site")
    if setup.is_complete():
        if request.user.is_authenticated and request.user.is_superuser:
            return redirect("setup-reauth")
        return redirect(reverse("admin:login") + "?next=" + reverse("setup"))
    return redirect("setup-code")


@never_cache
@sensitive_post_parameters("code")
def code(request):
    if setup.is_complete():
        return redirect("setup")
    error = ""
    if request.method == "POST":
        ok, error = setup.check_code(request.POST.get("code", ""), _client_ip(request))
        if ok:
            request.session.cycle_key()
            request.session[SESSION_TOKEN] = setup.code_token()
            return redirect("setup-step", step="site")
    return _page(request, "code", {"error": error}, status=400 if error else 200)


@never_cache
@sensitive_post_parameters("password")
def reauth(request):
    if not setup.is_complete():
        return redirect("setup")
    if not (request.user.is_authenticated and request.user.is_superuser):
        return redirect(reverse("admin:login") + "?next=" + reverse("setup"))
    if _fresh_signin(request):
        request.session[SESSION_REAUTH] = timezone.now().timestamp()
        return redirect("setup-step", step="site")
    error = ""
    has_password = request.user.has_usable_password()
    if request.method == "POST" and has_password:
        user = authenticate(
            request, username=request.user.get_username(), password=request.POST.get("password")
        )
        if user is not None and user.pk == request.user.pk:
            request.session[SESSION_REAUTH] = timezone.now().timestamp()
            return redirect("setup-step", step="site")
        error = "That isn't your password."
    context = {
        "error": error,
        "has_password": has_password,
        "providers": _signin_again_providers(request.user),
        "next_url": reverse("setup-reauth"),
    }
    return _page(request, "reauth", context, status=400 if error else 200)


def _fresh_signin(request):
    """This session signed in with Slack/Google/Microsoft in the last few minutes, as this
    user: that proves it's them as well as typing a password would. (allauth keeps a log of
    this session's sign-ins; a password sign-in still has to type the password here.)"""
    from allauth.account.authentication import get_authentication_records

    records = [
        r
        for r in get_authentication_records(request, request.user)
        if r.get("method") == "socialaccount"
    ]
    if not records:
        return False
    at = records[-1].get("at") or 0
    return 0 <= time.time() - at < FRESH_SIGNIN_SECONDS


def _signin_again_providers(user):
    """The sign-in options this user has linked that are turned on: [(id, label)]."""
    from apps.accounts import signin

    linked = set(user.socialaccount_set.values_list("provider", flat=True))
    return [
        (p.id, p.label)
        for p in signin.PROVIDERS
        if p.id in linked and signin.provider_enabled(p.id)
    ]


@never_cache
@sensitive_post_parameters("password", "password2", "dba_password", "email_password")
def step(request, step):
    if step not in dict(STEPS):
        return redirect("setup")
    if step in GUIDE_STEPS:
        return _guide(request, step)
    if not _allowed(request):
        return redirect("setup")
    handler = globals()[f"_step_{step}"]
    return handler(request)


def _guide(request, step):
    if not setup.is_complete():
        if not _allowed(request):
            return redirect("setup")
    elif not (request.user.is_authenticated and request.user.is_superuser):
        return redirect(reverse("admin:login") + "?next=" + request.path)
    names = [s for s, _ in STEPS]
    at = names.index(step)
    guide = setup_guide.BY_SLUG[step]
    context = {
        "back": names[at - 1],
        "next_step": names[at + 1],
        "next_label": dict(STEPS)[names[at + 1]],
        "guide": guide,
        "can_open": request.user.is_authenticated and request.user.is_superuser,
    }
    if context["can_open"]:
        rows, head, scripts = setup_guide.rows(guide, request)
        context.update({"rows": rows, "extra_head": head, "extra_scripts": scripts})
    return _page(request, step, context)


def in_wizard_session(request):
    """First install: is this the wizard's own browser session, signed in as a superuser?
    (The setup gate lets it use Config, for the guide's links.)"""
    user = getattr(request, "user", None)
    if not (user is not None and user.is_authenticated and user.is_superuser):
        return False
    token = setup.code_token()
    return bool(token) and request.session.get(SESSION_TOKEN) == token


def _user(request):
    return request.user if request.user.is_authenticated else None


# --- steps -------------------------------------------------------------------------------


def _origin(url):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def _step_site(request):
    from apps.reports import config as reports_config

    values = {s.name: v for s, v, _src in conf.current()}
    form = {
        "public_url": values["PUBLIC_BASE_URL"],
        "admin_url": values["ADMIN_BASE_URL"] or request.build_absolute_uri("/").rstrip("/"),
        "behind_proxy": values["BEHIND_TLS_PROXY"],
        "tz": reports_config.get()["default_tz"],
    }
    errors = []
    if request.method == "POST":
        form = {
            "public_url": request.POST.get("public_url", "").strip(),
            "admin_url": request.POST.get("admin_url", "").strip(),
            "behind_proxy": bool(request.POST.get("behind_proxy")),
            "tz": request.POST.get("tz", ""),
        }
        try:
            public = conf.parse(conf.BY_NAME["PUBLIC_BASE_URL"], form["public_url"])
            admin = conf.parse(conf.BY_NAME["ADMIN_BASE_URL"], form["admin_url"])
        except conf.InvalidValue as exc:
            errors.append(str(exc).split(": ", 1)[-1])
            public = admin = ""
        if not public:
            errors.append("Enter the public site's address.")
        if not timezones.valid(form["tz"]):
            errors.append("Pick a time zone.")
        if not errors:
            user = _user(request)
            hosts = [urlsplit(u).hostname for u in (public, admin) if u]
            current = request.get_host().split(":")[0]
            keep = [h for h in values["ALLOWED_HOSTS"] if h in ("localhost", "127.0.0.1")]
            conf.save("PUBLIC_BASE_URL", public, user)
            conf.save("ADMIN_BASE_URL", admin, user)
            conf.save("ALLOWED_HOSTS", list(dict.fromkeys([*hosts, current, *keep])), user)
            conf.save(
                "CSRF_TRUSTED_ORIGINS",
                list(dict.fromkeys(o for o in (_origin(public), _origin(admin)) if o)),
                user,
            )
            conf.save("BEHIND_TLS_PROXY", form["behind_proxy"], user)
            conf.save("TRUSTED_PROXY_COUNT", 1 if form["behind_proxy"] else 0, user)
            reports_config.save(default_tz=form["tz"], by=user)
            return _next("site")
    return _page(request, "site", {"form": form, "errors": errors, "zones": timezones.US_ZONES})


def _step_admin(request):
    User = get_user_model()
    existing = User.objects.filter(is_superuser=True).order_by("date_joined")
    form = {"username": "", "email": ""}
    errors = []
    if request.method == "POST":
        if request.POST.get("skip") and existing.exists():
            return _next("admin")
        form = {
            "username": request.POST.get("username", "").strip(),
            "email": request.POST.get("email", "").strip(),
        }
        password = request.POST.get("password", "")
        if not form["username"]:
            errors.append("Pick a username.")
        elif User.objects.filter(**{User.USERNAME_FIELD: form["username"]}).exists():
            errors.append("That username is taken.")
        if password != request.POST.get("password2", ""):
            errors.append("The two passwords don't match.")
        if not errors:
            candidate = User(**{User.USERNAME_FIELD: form["username"]}, email=form["email"])
            try:
                validate_password(password, user=candidate)
            except ValidationError as exc:
                errors.extend(exc.messages)
        if not errors:
            with transaction.atomic():
                user = User.objects.create_superuser(
                    username=form["username"],
                    email=form["email"],
                    password=password,
                    onboarding_step="welcome",
                )
                group, _ = Group.objects.get_or_create(name="administrator")
                user.groups.add(group)
            if not setup.is_complete():
                token = request.session.get(SESSION_TOKEN)
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                request.session[SESSION_TOKEN] = token  # login() starts a new session
            messages.success(request, f"Administrator {user.get_username()} created.")
            return _next("admin")
    return _page(request, "admin", {"form": form, "errors": errors, "existing": existing})


def _step_dba(request):
    errors, made = [], None
    suggested = dbroles.new_password()
    form = {"dba_name": "sss_dba"}
    can = _db_can_make_roles()
    if request.method == "POST":
        if request.POST.get("skip"):
            return _next("dba")
        form = {"dba_name": request.POST.get("dba_name", "").strip().lower()}
        password = request.POST.get("dba_password", "")
        if not request.POST.get("saved"):
            errors.append("Tick the box once you've saved the password somewhere safe.")
        if not errors:
            try:
                name = dbroles.create_dba(form["dba_name"], password)
                dbroles.ensure_readonly_role()
                made = name
            except dbroles.RoleError as exc:
                errors.append(str(exc))
        if made:
            messages.success(
                request,
                f"Database login {made} made (a superuser). The read-only role "
                f"{dbroles.READONLY_ROLE} is ready to GRANT to reporting logins.",
            )
            return _next("dba")
        suggested = password or suggested
    return _page(
        request,
        "dba",
        {
            "form": form,
            "errors": errors,
            "suggested": suggested,
            "can": can,
            "readonly": dbroles.READONLY_ROLE,
        },
    )


def _db_can_make_roles():
    return dbroles.can_make_roles()


EMAIL_FIELDS = [
    ("EMAIL_HOST", "email_host"),
    ("EMAIL_PORT", "email_port"),
    ("EMAIL_HOST_USER", "email_user"),
    ("EMAIL_HOST_PASSWORD", "email_password"),
    ("EMAIL_USE_TLS", "email_tls"),
    ("EMAIL_USE_SSL", "email_ssl"),
    ("DEFAULT_FROM_EMAIL", "email_from"),
]


def _step_email(request):
    values = {s.name: v for s, v, _src in conf.current()}
    form = {field: values[name] for name, field in EMAIL_FIELDS if name != "EMAIL_HOST_PASSWORD"}
    has_password = bool(values["EMAIL_HOST_PASSWORD"])
    errors = []
    if request.method == "POST":
        if request.POST.get("skip"):
            return _next("email")
        user = _user(request)
        parsed = {}
        for name, field in EMAIL_FIELDS:
            setting = conf.BY_NAME[name]
            raw = request.POST.get(field, "")
            if setting.kind == "bool":
                raw = "yes" if raw else "no"
            if name == "EMAIL_HOST_PASSWORD" and raw == "":
                continue
            try:
                parsed[name] = conf.parse(setting, raw)
            except conf.InvalidValue as exc:
                errors.append(str(exc))
        if parsed.get("EMAIL_USE_TLS") and parsed.get("EMAIL_USE_SSL"):
            errors.append("Pick STARTTLS or SSL/TLS, not both.")
        if not errors:
            for name, value in parsed.items():
                if name == "EMAIL_HOST_PASSWORD" or value != values[name]:
                    conf.save(name, value, user)
            conf.load(force=True)
            if request.POST.get("test"):
                to = (user.email if user else "") or request.POST.get("test_to", "").strip()
                try:
                    send_mail(
                        "Storm Spotter Suite: test message",
                        "Email from your Storm Spotter Suite works.",
                        None,
                        [to],
                    )
                    messages.success(request, f"Test message sent to {to}.")
                except Exception as exc:  # noqa: BLE001  shown to the installer
                    messages.error(request, f"The test message failed: {exc}")
                return redirect("setup-step", step="email")
            return _next("email")
        form.update({field: request.POST.get(field, "") for _n, field in EMAIL_FIELDS})
    return _page(request, "email", {"form": form, "errors": errors, "has_password": has_password})


def _step_nws(request):
    values = {s.name: v for s, v, _src in conf.current()}
    agent = values["NWS_USER_AGENT"]
    contact = agent[agent.find("(") + 1 : agent.rfind(")")] if "(" in agent else ""
    errors = []
    if request.method == "POST":
        contact = request.POST.get("contact", "").strip()
        if not contact or any(c in contact for c in "()\r\n"):
            errors.append("Enter an email address or web page where the NWS can reach you.")
        else:
            conf.save("NWS_USER_AGENT", f"storm-spotter-suite ({contact})", _user(request))
            return _next("nws")
    return _page(request, "nws", {"contact": contact, "errors": errors})


def _step_finish(request):
    if request.method == "POST":
        user = _user(request)
        if not setup.is_complete():
            if not get_user_model().objects.filter(is_superuser=True).exists():
                messages.error(request, "Create the first administrator before finishing.")
                return redirect("setup-step", step="admin")
            setup.complete(user)
            request.session.pop(SESSION_TOKEN, None)
            messages.success(request, "Setup is finished. The setup code no longer works.")
        else:
            request.session.pop(SESSION_REAUTH, None)
            messages.success(request, "Settings saved.")
        return redirect("console:status")
    values = {s.name: (v, src) for s, v, src in conf.current()}
    return _page(request, "finish", {"values": values})


def pending_page(request):
    """The public site while first-time setup is open."""
    html = render_to_string("setup/pending.html", request=request)
    response = HttpResponse(html, status=503)
    response["Retry-After"] = "300"
    return response
