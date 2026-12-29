from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import policies, privacy
from .forms import AgreeForm, DeactivateForm, OfficesForm, PhoneFormSet, ProfileForm, SharingForm
from .models import PolicyDocument


def _safe_next(request, default="/"):
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return default


@login_required
def profile(request):
    user = request.user
    if request.method == "POST":
        form = ProfileForm(request.POST, instance=user, prefix="p")
        phones = PhoneFormSet(request.POST, instance=user, prefix="phones")
        offices = OfficesForm(request.POST, user=user, prefix="o")
        # Sharing is saved only when the page sent it (older forms and scripts don't).
        sent = any(k.startswith("s-share_") for k in request.POST)
        share = SharingForm(request.POST if sent else None, user=user, prefix="s")
        if all(f.is_valid() for f in (form, phones, offices)) and (not sent or share.is_valid()):
            with transaction.atomic():
                form.instance.modified_by = user
                form.save()
                phones.save()
                offices.save()
                if sent:
                    share.save()
            messages.success(request, "Profile saved.")
            return redirect(_safe_next(request, reverse("account_profile")))
    else:
        form = ProfileForm(instance=user, prefix="p")
        phones = PhoneFormSet(instance=user, prefix="phones")
        offices = OfficesForm(user=user, prefix="o")
        share = SharingForm(user=user, prefix="s")
    return render(
        request,
        "accounts/profile.html",
        {
            "form": form,
            "phones": phones,
            "offices": offices,
            "share": share,
            "can_deactivate": not (user.is_staff or user.is_superuser),
            "photo": _photo_context(user),
            "privacy_contact": privacy.contact(),
            "missing": user.missing_profile_items(),
            "next": request.GET.get("next", ""),
        },
    )


def places_context(user, changes=None):
    """What Places → Home & Work's map needs (my-places.js)."""
    from django.conf import settings
    from django.templatetags.static import static

    from apps.core import basemaps

    from . import places

    saved = places.for_user(user)
    config = {
        "lookupUrl": reverse("account_places_lookup"),
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "tileUrlDark": settings.MAP_TILE_URL_DARK,
        "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK or settings.MAP_TILE_ATTRIBUTION,
        "center": list(_profile_center()),
        "basemaps": basemaps.for_map(),
        "places": {
            k: {"lat": p.location.y, "lon": p.location.x, "address": p.address}
            for k, p in saved.items()
        },
        "icons": places.ICONS,
        "markerIcon": {
            "iconUrl": static("vendor/leaflet/images/marker-icon.png"),
            "iconRetinaUrl": static("vendor/leaflet/images/marker-icon-2x.png"),
            "shadowUrl": static("vendor/leaflet/images/marker-shadow.png"),
        },
    }

    for kind, change in (changes or {}).items():
        # In a Django template, a missing "clear" key would call dict.clear().
        config["places"][kind] = {"cleared": True} if change.get("clear") else change
    return {
        "places_config": config,
        "place_kinds": [(k, label, config["places"].get(k)) for k, label in places.KINDS],
    }


@login_required
def places_home(request):
    """Places → Home & Work (owner request 2026-12-16; was on the profile)."""
    from apps.placefiles import hub

    return render(
        request,
        "accounts/places_home.html",
        {
            **places_context(request.user),
            **hub.tabs("home"),
        },
    )


@login_required
def places_tracking(request):
    """Places → Location tracking (owner request 2026-12-16; was on the profile)."""
    from apps.placefiles import hub
    from apps.slack import cards
    from apps.whereabouts import mine

    from .adapters import slack_link

    chosen = set(request.user.dm_events)
    names = mine.dm_choices()
    my_alerts = {
        "stale": mine.STALE_CHOICES.items(),
        # Chosen first (so they're easy to find), then the rest in NWS priority order.
        "events": [(n, True) for n in names if n in chosen]
        + [(n, False) for n in names if n not in chosen],
        "where": mine.my_position(request.user),
        "slack_why_not": slack_link(request.user)[1],
        "mentions_allowed": cards.get()["mention_inside"],
    }
    return render(
        request,
        "accounts/places_tracking.html",
        {"tracking": _tracking_context(request.user), "my_alerts": my_alerts,
         **hub.tabs("tracking")},
    )  # fmt: skip


def _photo_context(user):
    from allauth.socialaccount.models import SocialAccount

    from . import avatars, sharing

    cfg = avatars.get_config()
    order = avatars.signin_order(cfg)
    have = {a.source for a in user.avatars.all()}
    linked = set(SocialAccount.objects.filter(user=user).values_list("provider", flat=True))
    allowed = {"auto", "none"} | ({"upload"} if cfg["uploads"] else set()) | set(order)
    picked = avatars.pick(user, cfg)
    return {
        "cfg": cfg,
        "order": [(p, avatars.SOURCE_LABELS[p], p in have, p in linked) for p in order],
        "has_upload": "upload" in have,
        "picked": avatars.SOURCE_LABELS[picked.source] if picked else "",
        "choices": [(k, label, k in allowed) for k, label in avatars.CHOICES],
        "choice": user.avatar_choice,
        "shared_with": dict(sharing.LEVELS)[sharing.levels(user)["photo"]],
    }


def _tracking_context(user):
    from . import presence as pres
    from .models import LocationFix, UserPresence

    p = pres.get(user)
    days = pres.history_days(p)
    return {
        "p": p,
        "at_sign_in": UserPresence.AtSignIn.choices,
        "age_outs": [
            (m, f"{m} minutes" if m < 60 else f"{m // 60} hour{'s' if m >= 120 else ''}")
            for m in UserPresence.AGE_OUT_CHOICES
        ],  # fmt: skip
        "days": days,
        "day_choices": pres.history_choices(),
        "limit": pres.config()["history_days"],
        "count": LocationFix.objects.filter(user=user).count(),
        "record_mode": pres.RECORD_MODES[pres.config()["record_mode"]],
        "aprs": _aprs_live_context(user, p),
    }


def _aprs_live_context(user, presence):
    """APRS as live location (FR-174): offered while the site's APRS is on."""
    from apps.aprs import config as aprs_config

    if not (aprs_config.get()["enabled"] or presence.aprs_live):
        return None
    from . import presence as pres

    return {"callsign": user.callsign, "calls": pres.my_stations(user, presence),
            "messages": list(pres.APRS_MESSAGES.items()),
            "message_days": aprs_config.get()["message_days"]}  # fmt: skip


@login_required
@require_POST
def photo_save(request):
    """Profile → Profile photo: upload, remove, choose which photo shows, or fetch the
    sign-in photos again (FR-94, FR-180)."""
    return _photo_action(request, request.user, reverse("account_profile") + "#photo", "your")


def _photo_action(request, user, back, whose):
    """One Profile photo action for `user` (themselves, or an administrator for them)."""
    from . import avatars

    action = request.POST.get("action", "")
    if action == "upload":
        upload = request.FILES.get("photo")
        if upload is None:
            messages.error(request, "Choose a photo first.")
            return redirect(back)
        try:
            avatars.upload(user, upload)
        except avatars.AvatarError as exc:
            messages.error(request, str(exc))
            return redirect(back)
        if user.avatar_choice not in ("auto", "upload"):
            user.avatar_choice = "upload"
            user.save(update_fields=["avatar_choice", "modified_at"])
        messages.success(request, "Photo saved.")
    elif action == "remove":
        avatars.remove(user, request.POST.get("source", "upload")
                       if whose != "your" else "upload")  # fmt: skip
        messages.success(request, "Photo removed.")
    elif action == "refresh":
        found = [
            p
            for p in avatars.signin_order()
            if avatars.refresh_signin(user.pk, p, True) == "copied"
        ]
        if found:
            labels = " and ".join(avatars.SOURCE_LABELS[p] for p in found)
            messages.success(request, f"Fetched {whose} {labels} photo.")
        else:
            messages.info(
                request, "No sign-in photo found. Sign in with Slack or Google to add one."
                if whose == "your" else "No sign-in photo found for them."
            )  # fmt: skip
    else:
        choice = request.POST.get("choice", "")
        if choice in dict(avatars.CHOICES):
            user.avatar_choice = choice
            user.save(update_fields=["avatar_choice", "modified_at"])
            messages.success(request, "Photo choice saved.")
    return redirect(back)


def photo_file(request, pk):
    """A person's profile photo, to whoever may see it (the "Profile photo" line of Who sees
    my profile; always the person themselves)."""
    from django.http import HttpResponse
    from django.shortcuts import get_object_or_404

    from . import avatars, sharing
    from .models import User

    if not request.user.is_authenticated:
        raise Http404
    subject = get_object_or_404(User, pk=pk)
    if subject.pk != request.user.pk and (
        not subject.is_approved or "photo" not in sharing.visible(request.user, subject)
    ):
        raise Http404
    avatar = avatars.pick(subject)
    if avatar is None:
        raise Http404
    try:
        data = avatars.read_bytes(avatar)
    except OSError as exc:
        raise Http404 from exc
    response = HttpResponse(data, content_type="image/jpeg")
    # The link carries the photo's version, so a changed photo is a new URL.
    response["Cache-Control"] = "private, max-age=86400"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def places_save(request):
    """Places → Home & Work: set or clear Home and Work (private to the person)."""
    from . import places

    if request.method != "POST":
        return redirect("places-home")
    problems = []
    if request.POST.get("home_in_positions_shown"):
        wanted = bool(request.POST.get("home_in_positions"))
        if wanted != request.user.home_in_positions:
            request.user.home_in_positions = wanted
            request.user.save(update_fields=["home_in_positions", "modified_at"])
    for kind, label in places.KINDS:
        if request.POST.get(f"{kind}_clear"):
            places.save(request.user, kind, clear=True)
            continue
        lat, lon = request.POST.get(f"{kind}_lat", ""), request.POST.get(f"{kind}_lon", "")
        address = request.POST.get(f"{kind}_address", "").strip()
        if not (lat or lon or address):
            continue
        try:
            if not lat and not lon:
                lat, lon = places.lookup_for_user(request.user, address)
            places.save(request.user, kind, lat, lon, address)
        except places.PlaceError as exc:
            problems.append(f"{label}: {exc}")
    if problems:
        messages.error(request, " ".join(problems))
    else:
        messages.success(request, "Your places are saved. Only you see them, on your map.")
    return redirect("places-home")


@login_required
def places_lookup(request):
    """JSON: an address on the map, for the My places picker. Not cached or kept."""
    from django.http import JsonResponse

    from . import places

    try:
        lat, lon = places.lookup_for_user(request.user, request.GET.get("q", ""))
    except places.LookupLimited as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=429)
    except places.PlaceError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "lat": lat, "lon": lon})


@login_required
def pending(request):
    if request.user.is_approved:
        return redirect("/")
    return render(request, "accounts/pending.html")


@login_required
def agree(request):
    if request.method == "POST":
        form = AgreeForm(request.POST, user=request.user)
        if form.is_valid():
            form.save(request)
            request.session["policies_ok"] = True
            return redirect(_safe_next(request))
    else:
        form = AgreeForm(user=request.user)
    return render(
        request, "accounts/agree.html", {"form": form, "next": request.GET.get("next", "")}
    )


def policy(request, slug):
    if slug not in policies.SLUGS:
        raise Http404
    text = policies.read_policy(slug)
    if text is None:
        raise Http404
    doc = PolicyDocument.objects.filter(slug=slug, content_sha256=policies.digest(text)).first()
    return render(
        request,
        "accounts/_policy.html" if request.GET.get("popup") == "1" else "accounts/policy.html",
        {
            "html": policies.render_markdown(text),
            "doc": doc,
            "slug": slug,
            "privacy_contact": privacy.contact() if slug == "privacy-policy" else None,
        },
    )


def provider_login(request, provider):
    """Start a Slack/Google/Microsoft sign-in, only when that option is turned on."""
    import importlib

    from allauth.socialaccount.providers import registry

    from . import signin

    if not signin.provider_enabled(provider):
        raise Http404("That sign-in option is turned off.")
    package = registry.get_class(provider).get_package()
    return importlib.import_module(f"{package}.views").oauth2_login(request)


def admin_login(request, extra_context=None):
    """Admin panel sign-in: the same page and options as the public site (allauth),
    on the admin host with its own session. Only staff get past this into the admin."""
    if request.user.is_authenticated and not request.user.is_staff:
        return render(request, "accounts/admin_not_staff.html", status=403)
    target = _safe_next(request, reverse("admin:index"))
    if request.user.is_authenticated:
        return redirect(target)
    return redirect_to_login(target, reverse("account_login"))


def _profile_center():
    from apps.alerts.models import Office

    office = Office.objects.filter(is_primary=True).exclude(boundary__isnull=True).first()
    if office is None:
        return (33.5, -86.8)
    c = office.boundary.centroid
    return (c.y, c.x)


@login_required
def prefs_save(request):
    """JSON {"changes": {name: value or null}} from static/js/prefs.js (FR-84)."""
    import json

    from django.http import JsonResponse

    from . import prefs

    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST only."}, status=405)
    if len(request.body) > 6 * prefs.MAX_BYTES:
        return JsonResponse({"ok": False, "error": "Too large."}, status=413)
    try:
        changes = json.loads(request.body or b"{}").get("changes")
        if not isinstance(changes, dict) or not changes:
            raise prefs.PrefError("Nothing to save.")
        saved = prefs.save(request.user, changes)
    except (ValueError, AttributeError) as exc:
        msg = str(exc) if isinstance(exc, prefs.PrefError) else "Bad request."
        return JsonResponse({"ok": False, "error": msg}, status=400)
    return JsonResponse({"ok": True, "saved": saved})


@login_required
def prefs_manage(request):
    """Profile → Display settings: keep them with the account or not, or reset them."""
    from . import prefs

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "reset":
            prefs.reset(request.user)
            messages.success(request, "Display settings are back to their defaults.")
        elif action == "sync":
            on = request.POST.get("sync") == "1"
            prefs.set_sync(request.user, on)
            messages.success(
                request,
                "Display settings are saved with your account."
                if on
                else "Display settings are now kept on each device only.",
            )
    return redirect(reverse("account_profile") + "#display-settings")


# --- FR-119 deactivation ------------------------------------------------------------------


@login_required
def deactivate(request):
    """Deactivate my own account. Contact details are kept but shown to administrators only
    (FR-120); name and callsign stay on past reports and net logs. Only an administrator can
    reactivate it. Staff accounts can't: another administrator takes their role away first."""
    from django.contrib.auth import logout
    from django.utils import timezone

    user = request.user
    blocked = user.is_staff or user.is_superuser
    form = DeactivateForm(request.POST or None)
    if request.method == "POST" and not blocked and form.is_valid():
        from . import deactivation

        deactivation.deactivate(user, timezone.now())
        logout(request)
        return render(request, "accounts/deactivated.html")
    return render(request, "accounts/deactivate.html", {"form": form, "blocked": blocked})


@login_required
def export_data(request):
    """Download my data: a ZIP of everything kept about my account (apps.accounts.export)."""
    from django.http import HttpResponse
    from django.utils import timezone

    from . import export

    if not export.allowed(request.user):
        messages.error(
            request,
            f"You downloaded your data a few minutes ago. Try again in "
            f"{export.COOLDOWN // 60} minutes.",
        )
        return redirect(reverse("account_profile") + "#my-data")
    content = export.build(request.user)
    name = f"my-data-{request.user.username}-{timezone.localtime():%Y%m%d-%H%M}.zip"
    response = HttpResponse(content, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "no-store"
    return response


# --- FR-96 profiles and the spotter directory ----------------------------------------------


def _profile_viewer(request):
    from django.core.exceptions import PermissionDenied

    from . import sharing

    if not request.user.is_authenticated:
        return None
    ctx = sharing.Viewer(request.user)
    if not ctx.ok:
        raise PermissionDenied("Profiles are for approved accounts.")
    return ctx


def person(request, pk):
    from django.shortcuts import get_object_or_404

    from . import sharing
    from .models import User

    ctx = _profile_viewer(request)
    if ctx is None:
        return redirect_to_login(request.get_full_path())
    from . import suspension as susp

    subject = get_object_or_404(User, pk=pk, approval_status=User.Approval.APPROVED)
    acting = susp.level(request.user)
    if not subject.is_active and not subject.is_deactivated and not acting:
        raise Http404("No such person.")  # suspended / removed: moderators and admins only
    data = sharing.profile(request.user, subject)
    from . import trail

    context = {"p": data, "is_me": subject.pk == request.user.pk, "admin": ctx.admin,
               "official": ctx.official(subject), "labels": sharing.LABELS,
               "trail_ok": trail.scope(request.user, subject) is not None,
               "photo_shown": "photo" in data["shown"],
               "can_edit": acting == "admin" and subject.pk != request.user.pk}  # fmt: skip
    if data and not data["inactive"]:
        from apps.uls.verify import name_notes

        shown_calls = {data["callsign"], data.get("gmrs", "")} - {""}
        context["fcc_names"] = [n for n in name_notes(subject) if n[0] in shown_calls]
    if acting:
        open_ = susp.current(subject)
        context["standing"] = {
            "level": acting,
            "current": open_,
            "current_text": " ".join(susp.describe(open_)) if open_ else "",
            "can_lift": open_ is not None and susp.why_not_lift(request.user, open_) is None,
            "why_not": susp.why_not_suspend(request.user, subject),
            "durations": susp.durations(request.user),
            "history": subject.suspensions.select_related("suspended_by", "lifted_by").order_by(
                "-suspended_at"
            )[:10],
        }
    return render(request, "accounts/person.html", context)


def _admin_subject(request, pk):
    """The person an administrator is editing (any account but their own), else 404."""
    from django.shortcuts import get_object_or_404

    from . import suspension as susp
    from .models import User

    if not susp.is_admin(request.user):
        raise Http404("No such page.")
    return get_object_or_404(User, pk=pk)


@login_required
def person_edit(request, pk):
    """An administrator edits someone's profile: the same About, phones, CWAs, Who sees
    and photo as the person's own Profile page (owner request 2026-12-16). Their sign-in
    (email, password, linked accounts, two-factor) stays theirs; roles, approval and
    suspension are in Config → Accounts and on the profile page."""
    import logging

    from . import avatars

    subject = _admin_subject(request, pk)
    if subject.pk == request.user.pk:
        return redirect("account_profile")
    if request.method == "POST":
        form = ProfileForm(request.POST, instance=subject, prefix="p")
        phones = PhoneFormSet(request.POST, instance=subject, prefix="phones")
        offices = OfficesForm(request.POST, user=subject, prefix="o")
        share = SharingForm(request.POST, user=subject, prefix="s")
        if all(f.is_valid() for f in (form, phones, offices, share)):
            with transaction.atomic():
                form.instance.modified_by = request.user
                form.save()
                phones.save()
                offices.save()
                share.save()
            logging.getLogger(__name__).info(
                "Profile of user %s edited by administrator %s", subject.pk, request.user.pk
            )
            messages.success(request, f"Saved {subject.get_full_name() or subject.username}'s "
                             "profile.")  # fmt: skip
            return redirect("person-edit", pk=subject.pk)
    else:
        form = ProfileForm(instance=subject, prefix="p")
        phones = PhoneFormSet(instance=subject, prefix="phones")
        offices = OfficesForm(user=subject, prefix="o")
        share = SharingForm(user=subject, prefix="s")
    return render(request, "accounts/person_edit.html", {
        "subject": subject, "form": form, "phones": phones, "offices": offices,
        "share": share, "photo": _photo_context(subject),
        "have_photos": [(a.source, avatars.SOURCE_LABELS.get(a.source, a.source))
                        for a in subject.avatars.all()],
    })  # fmt: skip


@login_required
@require_POST
def person_photo_edit(request, pk):
    """An administrator changes someone's profile photo (e.g. removes an unsuitable one)."""
    subject = _admin_subject(request, pk)
    back = reverse("person-edit", args=[subject.pk]) + "#photo"
    return _photo_action(request, subject, back, "their")


def _until(request, choice):
    """The end chosen on the suspend form, or None for no end. Raises SuspendError."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from django.utils import timezone as dj_tz

    from apps.reports.config import user_time_zone

    from . import suspension as susp

    if choice == susp.NO_END:
        return None
    if choice == susp.UNTIL_DATE:
        text = request.POST.get("until", "").strip()
        try:
            naive = datetime.fromisoformat(text)
        except ValueError as exc:
            raise susp.SuspendError("Pick the date and time it ends.") from exc
        return naive.replace(tzinfo=ZoneInfo(user_time_zone(request.user)))
    hours = {key: h for key, _, h in susp.durations(request.user)}.get(choice)
    if hours is None:
        raise susp.SuspendError("Pick how long.")
    return dj_tz.now() + timedelta(hours=hours)


@require_POST
def person_suspend(request, pk):
    from django.shortcuts import get_object_or_404

    from . import suspension as susp
    from .models import User, UserSuspension

    target = get_object_or_404(User, pk=pk)
    if susp.level(request.user) is None:
        raise Http404
    try:
        kind = request.POST.get("kind") or UserSuspension.Kind.SUSPEND
        if susp.level(request.user) != "admin":
            kind = UserSuspension.Kind.SUSPEND
        until = _until(request, request.POST.get("duration", ""))
        if until is None and susp.level(request.user) != "admin":
            raise susp.SuspendError("Moderators can suspend for 48 hours at most.")
        done = susp.suspend(target, request.user, request.POST.get("reason", ""), kind, until)
        what, when = susp.describe(done)
        messages.success(request, f"{target.get_full_name() or target.username} {what} {when}. "
                         "Administrators have been told.")  # fmt: skip
    except susp.SuspendError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("person", args=[pk]) + "#standing")


@require_POST
def person_lift(request, pk):
    from django.shortcuts import get_object_or_404

    from . import suspension as susp
    from .models import User

    target = get_object_or_404(User, pk=pk)
    open_ = susp.current(target)
    if susp.level(request.user) is None or open_ is None:
        raise Http404
    try:
        susp.lift(open_, request.user)
        messages.success(request, "Lifted.")
    except susp.SuspendError as exc:
        messages.error(request, str(exc))
    return redirect(_safe_next(request, reverse("person", args=[pk]) + "#standing"))


def people(request):
    """The spotter directory: approved, active people with their profile on (officials see
    everyone active), searchable by name, callsign or CWA."""
    from django.db.models import Q

    from .models import User

    ctx = _profile_viewer(request)
    if ctx is None:
        return redirect_to_login(request.get_full_path())
    query = request.GET.get("q", "").strip()
    qs = User.objects.filter(approval_status=User.Approval.APPROVED, is_active=True)
    if not ctx.official():
        qs = qs.filter(Q(profile_public=True) | Q(pk=request.user.pk))
    if query:
        qs = qs.filter(
            Q(first_name__icontains=query) | Q(last_name__icontains=query)
            | Q(callsign__icontains=query) | Q(gmrs_callsign__icontains=query)
            | Q(offices__code__iexact=query)
        ).distinct()  # fmt: skip
    qs = qs.order_by("last_name", "first_name", "callsign")
    total = qs.count()
    rows = []
    for u in qs.prefetch_related("offices", "avatars")[:200]:
        shown = ctx.visible(u)
        rows.append({
            "u": u,
            "photo": "photo" in shown,
            "gmrs": (u.gmrs_callsign or "") if "gmrs" in shown else "",
            "cwas": sorted(o.code for o in u.offices.all()) if "cwas" in shown else [],
        })  # fmt: skip
    from apps.uls.verify import prime

    prime([c for r in rows for c in (r["u"].callsign, r["gmrs"]) if c])  # one lookup, cached
    return render(request, "accounts/people.html", {"rows": rows, "query": query, "total": total})


# --- FR-85/86/87 status and position --------------------------------------------------------


@login_required
@require_POST
def presence_save(request):
    """The map's status control: status, live tracking on/off, and tracked positions
    (recorded at most once a minute, apps.accounts.presence). Answers {"status",
    "tracking", "record", "share"}."""
    import json

    from django.http import JsonResponse

    from . import presence

    try:
        data = (
            json.loads(request.body or b"{}")
            if request.content_type == "application/json"
            else request.POST
        )
        tracking = data.get("tracking")
        result = presence.update(
            request.user, data.get("status") or None,
            tracking=None if tracking is None else tracking in (True, "1", "true"),
            lat=data.get("lat"), lon=data.get("lon"), accuracy=data.get("accuracy"),
            device=data.get("device"), claim=data.get("claim") in (True, "1", "true"),
        )  # fmt: skip
    except (ValueError, presence.PresenceError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(result)


TRAIL_HOURS = [("6", "Last 6 hours"), ("24", "Last 24 hours"), ("72", "Last 3 days"),
               ("168", "Last 7 days"), ("all", "Everything kept")]  # fmt: skip


def person_trail(request, pk):
    """A person's location history on a map, for those allowed (apps.accounts.trail).
    ``?format=json`` answers the points alone, for toggling a trail on the live and net maps
    (owner request 2026-12-08)."""
    from datetime import timedelta

    from django.conf import settings
    from django.core.exceptions import PermissionDenied
    from django.shortcuts import get_object_or_404
    from django.templatetags.static import static
    from django.utils import timezone as dj_tz

    from . import trail
    from .models import User

    as_json = request.GET.get("format") == "json"
    ctx = _profile_viewer(request)
    if ctx is None:
        if as_json:
            from django.http import JsonResponse

            return JsonResponse({"error": "Sign in first."}, status=403)
        return redirect_to_login(request.get_full_path())
    subject = get_object_or_404(User, pk=pk)
    hours = request.GET.get("hours", "24")
    if hours not in dict(TRAIL_HOURS):
        hours = "24"
    since = None if hours == "all" else dj_tz.now() - timedelta(hours=int(hours))
    net_id = request.GET.get("net", "")
    points = trail.fixes(request.user, subject, since=since)
    if points is None and as_json:
        from django.http import JsonResponse

        return JsonResponse({"error": "You can't see this person's location history."}, status=403)
    if points is None:
        raise PermissionDenied("You can't see this person's location history.")
    if net_id.isdigit():
        from apps.nets.models import Station

        spans = Station.objects.filter(net_id=int(net_id), user=subject).values_list(
            "checked_in_at", "checked_out_at"
        )
        now = dj_tz.now()
        points = [p for p in points if any(a <= p[0] <= (b or now) for a, b in spans)]
    data = [
        {"at": at.isoformat().replace("+00:00", "Z"), "lat": round(loc.y, 6),
         "lon": round(loc.x, 6), "acc": acc, "status": st, "ncs": src == "ncs",
         "aprs": src == "aprs"}
        for at, loc, acc, st, src in points
    ]  # fmt: skip
    if as_json:
        from django.http import JsonResponse

        name = subject.callsign or subject.display_name
        return JsonResponse({"name": name, "points": data})
    return render(
        request,
        "accounts/trail.html",
        {
            "subject": subject,
            "points": data,
            "count": len(data),
            "hours": hours,
            "hour_choices": TRAIL_HOURS,
            "net_id": net_id if net_id.isdigit() else "",
            "is_me": subject.pk == request.user.pk,
            "trail_config": {
                "tileUrl": settings.MAP_TILE_URL,
                "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
                "tileUrlDark": settings.MAP_TILE_URL_DARK,
                "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK
                or settings.MAP_TILE_ATTRIBUTION,
                "points": data,
                "markerIcon": static("vendor/leaflet/images/marker-icon.png"),
            },
        },
    )


@login_required
@require_POST
def tracking_settings(request):
    """Places → Location tracking: at sign-in, age-out, history kept; or delete history."""
    from . import presence
    from .models import LocationFix

    if request.POST.get("delete_history"):
        count = LocationFix.objects.filter(user=request.user).delete()[0]
        messages.success(request, f"Deleted your location history ({count} positions).")
        return redirect("places-tracking")
    aprs = request.POST.get("aprs_form") == "1"
    if request.POST.get("alerts_form") == "1":
        from apps.whereabouts import mine

        user = request.user
        known = set(mine.dm_choices())
        user.dm_events = [n for n in request.POST.getlist("dm_events") if n in known]
        try:
            stale = int(request.POST.get("my_alerts_stale_minutes", ""))
        except ValueError:
            stale = user.my_alerts_stale_minutes
        if stale in mine.STALE_CHOICES:
            user.my_alerts_stale_minutes = stale
        user.toast_my_alerts = bool(request.POST.get("toast_my_alerts"))
        user.toast_aprs = bool(request.POST.get("toast_aprs"))
        fields = ["dm_events", "my_alerts_stale_minutes", "toast_my_alerts", "toast_aprs"]
        from apps.slack import cards

        if cards.get()["mention_inside"]:  # the box is only there when mentions are on
            user.slack_mention_inside = bool(request.POST.get("slack_mention_inside"))
            fields.append("slack_mention_inside")
        user.save(update_fields=[*fields, "modified_at"])
    try:
        current = presence.get(request.user)
        before = (presence.aprs_calls(request.user, current),
                  presence.aprs_message_calls(request.user, current))  # fmt: skip
        saved = presence.save_settings(
            request.user,
            at_sign_in=request.POST.get("at_sign_in") or None,
            age_out=request.POST.get("age_out") or None,
            days=request.POST.get("history_days") or None,
            aprs_live=(request.POST.get("aprs_live") == "on") if aprs else None,
            aprs_ssids=request.POST.get("aprs_ssids", "") if aprs else None,
            aprs_messages=request.POST.get("aprs_messages") if aprs else None,
        )
        after = (presence.aprs_calls(request.user, saved),
                 presence.aprs_message_calls(request.user, saved))  # fmt: skip
        if after != before:
            # The monitor follows the new list from now, not at the next 5-minute sync.
            from django.db import transaction

            from apps.aprs.tasks import sync_monitor

            transaction.on_commit(sync_monitor.delay)
        messages.success(request, "Location tracking settings saved.")
    except (ValueError, presence.PresenceError) as exc:
        messages.error(request, str(exc))
    return redirect("places-tracking")
