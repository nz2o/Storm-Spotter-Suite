"""One-time setup for approved public accounts (FR-196)."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.alerts.models import Office

from . import places, policies, prefs, presence
from .forms import AgreeForm, ProfileForm, SharingForm, normalize_phone
from .models import User, UserOffice, UserPresence
from .views import _safe_next

STEPS = {
    "welcome": "Welcome to Storm Spotter Suite",
    "policies": "Site agreements",
    "contact": "Your contact information",
    "location": "Your area",
    "privacy": "Privacy and tracking",
    "display": "Live map preferences",
    "review": "Review your settings",
}
MAP = "sss.map.prefs"


class ProfileStep(ProfileForm):
    """Use the profile validators without overwriting fields on other steps."""

    keep = ()

    def __init__(self, data, user):
        super().__init__(data, instance=user)
        self.fields = {name: self.fields[name] for name in self.keep}

    def save(self):
        user = self.instance
        fields = list(self.keep)
        if "zip_code" in self.changed_data:
            from apps.core import zipcodes

            user.zip_location = zipcodes.resolve(user.zip_code) if user.zip_code else None
            fields.append("zip_location")
        user.modified_by = user
        user.save(update_fields=[*fields, "modified_at", "modified_by"])


class ContactStep(ProfileStep):
    keep = (
        "first_name",
        "last_name",
        "callsign",
        "gmrs_callsign",
        "emergency_contact_name",
        "emergency_contact_phone",
    )

    def __init__(self, data, user):
        super().__init__(data, user)
        for name in ("emergency_contact_name", "emergency_contact_phone"):
            self.fields[name].help_text = ""
            self.fields[name].hide_optional = False
        self.phone = user.phones.order_by("-is_primary", "pk").first()
        self.fields["phone"] = forms.CharField(
            label="Primary phone",
            max_length=24,
            required=bool(self.phone),
            initial=self.phone.number if self.phone else "",
            widget=forms.TextInput(attrs={"type": "tel"}),
        )
        self.order_fields(["first_name", "last_name", "phone"])

    def clean_phone(self):
        number = normalize_phone(self.cleaned_data["phone"])
        if (
            number
            and self.instance.phones.filter(number=number)
            .exclude(pk=getattr(self.phone, "pk", None))
            .exists()
        ):
            raise forms.ValidationError("That number is already on your profile.")
        return number

    def save(self):
        super().save()
        number = self.cleaned_data["phone"]
        if not number:
            return
        user = self.instance
        if self.phone:
            self.phone.number = number
            self.phone.modified_by = user
            self.phone.save(update_fields=["number", "modified_at", "modified_by"])
        else:
            user.phones.create(number=number, is_primary=True, created_by=user, modified_by=user)


class LocationStep(ProfileStep):
    keep = ("time_zone", "zip_code")

    def __init__(self, data, user):
        super().__init__(data, user)
        row = UserOffice.objects.filter(user=user, is_primary=True).first()
        self.fields["primary"] = forms.ModelChoiceField(
            label="Primary NWS forecast office",
            required=False,
            queryset=Office.objects.filter(is_listed=True).order_by("code"),
            initial=row.office_id if row else None,
            empty_label="Use the site office",
        )
        self.fields["primary"].label_from_instance = lambda o: f"{o.code} — {o.name}"
        home = places.for_user(user).get("home")
        self.fields["latitude"] = forms.FloatField(
            label="Home latitude",
            min_value=-90,
            max_value=90,
            required=False,
            initial=home.location.y if home else None,
        )
        self.fields["longitude"] = forms.FloatField(
            label="Home longitude",
            min_value=-180,
            max_value=180,
            required=False,
            initial=home.location.x if home else None,
            help_text="Decimal degrees. You can also set Home later in Places → Home & Work.",
        )

    def clean(self):
        data = super().clean()
        if (data.get("latitude") is None) != (data.get("longitude") is None):
            raise forms.ValidationError("Enter both Home coordinates or leave both blank.")
        return data

    def save(self):
        super().save()
        if "primary" in self.changed_data:
            UserOffice.objects.filter(user=self.instance, is_primary=True).update(is_primary=False)
            if office := self.cleaned_data["primary"]:
                UserOffice.objects.update_or_create(
                    user=self.instance, office=office, defaults={"is_primary": True}
                )
        if self.cleaned_data["latitude"] is not None and {"latitude", "longitude"}.intersection(
            self.changed_data
        ):
            places.save(
                self.instance, "home", self.cleaned_data["latitude"], self.cleaned_data["longitude"]
            )


class PrivacyStep(SharingForm):
    def __init__(self, data, user):
        super().__init__(data, user=user)
        self.fields["at_sign_in"] = forms.ChoiceField(
            label="Live tracking at sign-in",
            choices=UserPresence.AtSignIn.choices,
            initial=presence.get(user).at_sign_in,
            help_text="Tracking needs permission and records positions while the map is open.",
        )

    def save(self):
        super().save()
        presence.save_settings(self.user, at_sign_in=self.cleaned_data["at_sign_in"])


class DisplayStep(ProfileStep):
    keep = ("home_radar",)

    def __init__(self, data, user):
        super().__init__(data, user)
        self.fields[
            "home_radar"
        ].help_text = "Automatic selects a nearby station. A Home radar overrides that choice."
        settings = prefs.for_user(user)
        if settings["sync"]:
            saved = settings["data"].get(MAP)
            self.map_settings = saved if isinstance(saved, dict) else {}
            self.fields["theme"] = forms.ChoiceField(
                label="Map style",
                choices=[("dark", "Dark"), ("light", "Light")],
                initial=self.map_settings.get("theme", "dark"),
            )
            self.fields["radar"] = forms.BooleanField(
                label="Show radar on the live map",
                required=False,
                initial=self.map_settings.get("radar", False),
            )

    def save(self):
        if "theme" in self.fields:
            prefs.save(
                self.instance,
                {
                    MAP: {
                        **self.map_settings,
                        "theme": self.cleaned_data["theme"],
                        "radar": self.cleaned_data["radar"],
                    }
                },
            )
        super().save()


OPTIONAL = {
    "contact": ContactStep,
    "location": LocationStep,
    "privacy": PrivacyStep,
    "display": DisplayStep,
}


def agreements(user):
    # A newer version of an accepted document does not require a second agreement.
    accepted = set(user.policy_acceptances.values_list("document__slug", flat=True))
    docs = policies.current_documents()
    return [d for d in docs if d.slug not in accepted], [d for d in docs if d.slug in accepted]


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def wizard(request, replay_step=None):
    user = request.user
    posting = request.method == "POST"
    if posting:
        # Re-read inside the lock so another device cannot replay a completed step.
        user = User.objects.select_for_update().get(pk=user.pk)
    if not user.is_approved:
        return redirect("account_pending")
    # Replay is optional. Its position belongs to this tab, never to the account.
    replay = replay_step is not None
    if replay:
        if user.onboarding_step:
            return redirect("account_onboarding")
        if replay_step not in STEPS:
            raise Http404
        step = replay_step
        target = reverse("account_profile")
        resume = request.path
    else:
        step = user.onboarding_step
        if not step:
            return redirect("home")
        target = _safe_next(request)
        resume = reverse("account_onboarding", query={"next": target} if target != "/" else None)
    if posting and request.POST.get("step") != step:
        return redirect(resume)
    steps = list(STEPS)
    index = steps.index(step)
    action = request.POST.get("action")
    data = request.POST if posting and action == "continue" else None
    accepted = []
    form = None
    if step == "policies" and replay:
        accepted = policies.current_documents()
    elif step == "policies":
        outstanding, accepted = agreements(user)
        form = AgreeForm(data, user=user, documents=outstanding)
    elif step in OPTIONAL:
        form = OPTIONAL[step](data, user)

    destination = None
    if posting and action == "back" and index:
        destination = steps[index - 1]
    elif posting and action == "skip" and step in OPTIONAL:
        destination = steps[index + 1]
    elif data is not None and (form is None or form.is_valid()):
        if step == "review":
            if replay:
                return redirect(target)
            outstanding, _ = agreements(user)
            destination = "policies" if outstanding or not user.age_attested_at else ""
        else:
            if step == "policies" and not replay:
                form.save(request)
            elif form:
                try:
                    form.save()
                except prefs.PrefError as exc:
                    messages.error(request, f"{exc} Check your map settings or skip this step.")
                    return redirect(resume)
            destination = steps[index + 1]
    if destination is not None:
        if replay:
            return redirect("account_replay", replay_step=destination)
        user.onboarding_step = destination
        user.save(update_fields=["onboarding_step", "modified_at"])
        if not destination:
            request.session["policies_ok"] = True
            return redirect(target)
        return redirect(resume)
    context = {
        "step": step,
        "replay": replay,
        "title": STEPS[step],
        "number": index + 1,
        "count": len(steps),
        "form": form,
        "accepted": accepted,
        "optional": step in OPTIONAL,
        "next": target,
    }
    if step == "review":
        context.update(
            missing=user.missing_profile_items(),
            office=UserOffice.objects.filter(user=user, is_primary=True).first(),
            tracking=presence.get(user).get_at_sign_in_display(),
            map_settings=prefs.for_user(user)["data"].get(MAP, {}),
        )
    return render(request, "accounts/onboarding.html", context)
