from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from . import policies
from .forms import AgreeForm, OfficesForm, PhoneFormSet, ProfileForm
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
        if form.is_valid() and phones.is_valid() and offices.is_valid():
            with transaction.atomic():
                form.instance.modified_by = user
                form.save()
                phones.save()
                offices.save()
            messages.success(request, "Profile saved.")
            return redirect(_safe_next(request, reverse("account_profile")))
    else:
        form = ProfileForm(instance=user, prefix="p")
        phones = PhoneFormSet(instance=user, prefix="phones")
        offices = OfficesForm(user=user, prefix="o")
    return render(
        request,
        "accounts/profile.html",
        {
            "form": form,
            "phones": phones,
            "offices": offices,
            "missing": user.missing_profile_items(),
            "next": request.GET.get("next", ""),
        },
    )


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
