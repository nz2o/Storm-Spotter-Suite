from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import policies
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
    from django.conf import settings
    from django.templatetags.static import static

    from apps.placefiles import views as placefile_views

    from . import places

    saved = places.for_user(user)
    places_config = {
        "lookupUrl": reverse("account_places_lookup"),
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "tileUrlDark": settings.MAP_TILE_URL_DARK,
        "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK or settings.MAP_TILE_ATTRIBUTION,
        "center": list(_profile_center()),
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
    return render(
        request,
        "accounts/profile.html",
        {
            "places_config": places_config,
            "place_kinds": [(k, label, saved.get(k)) for k, label in places.KINDS],
            "form": form,
            "phones": phones,
            "offices": offices,
            "share": share,
            "can_deactivate": not (user.is_staff or user.is_superuser),
            "missing": user.missing_profile_items(),
            "next": request.GET.get("next", ""),
            **placefile_views.mine_context(user),
        },
    )


@login_required
def places_save(request):
    """Profile → My places: set or clear Home and Work (private to the person)."""
    from . import places

    if request.method != "POST":
        return redirect(reverse("account_profile") + "#my-places")
    problems = []
    for kind, label in places.KINDS:
        if request.POST.get(f"{kind}_clear"):
            places.save(request.user, kind, clear=True)
            continue
        lat, lon = request.POST.get(f"{kind}_lat", ""), request.POST.get(f"{kind}_lon", "")
        if not lat and not lon:
            continue  # not set, leave as it is
        try:
            places.save(request.user, kind, lat, lon, request.POST.get(f"{kind}_address", ""))
        except places.PlaceError as exc:
            problems.append(f"{label}: {exc}")
    if problems:
        messages.error(request, " ".join(problems))
    else:
        messages.success(request, "Your places are saved. Only you see them, on your map.")
    return redirect(reverse("account_profile") + "#my-places")


@login_required
def places_lookup(request):
    """JSON: an address on the map, for the My places picker. Not cached or kept."""
    from django.core.cache import cache
    from django.http import JsonResponse

    from . import places

    key = f"places-lookup:{request.user.pk}"
    count = cache.get(key, 0)
    if count >= 20:
        return JsonResponse({"ok": False, "error": "Too many lookups; wait a minute."}, status=429)
    cache.set(key, count + 1, 60)
    try:
        lat, lon = places.lookup(request.GET.get("q", ""))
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
    doc = PolicyDocument.objects.filter(slug=slug, is_current=True).first()
    return render(
        request,
        "accounts/policy.html",
        {"html": policies.render_markdown(text), "doc": doc, "slug": slug},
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
    target = request.GET.get("next") or reverse("admin:index")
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
    context = {"p": data, "is_me": subject.pk == request.user.pk, "admin": ctx.admin,
               "official": ctx.official(subject), "labels": sharing.LABELS}  # fmt: skip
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
    for u in qs.prefetch_related("offices")[:200]:
        shown = ctx.visible(u)
        rows.append({
            "u": u,
            "gmrs": (u.gmrs_callsign or "") if "gmrs" in shown else "",
            "cwas": sorted(o.code for o in u.offices.all()) if "cwas" in shown else [],
        })  # fmt: skip
    return render(request, "accounts/people.html", {"rows": rows, "query": query, "total": total})
