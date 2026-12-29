"""Signup, policy agreement and profile forms.

allauth imports this module while building its signup forms (ACCOUNT_SIGNUP_FORM_CLASS),
so nothing here may import allauth.account.forms.
"""

import re

from django import forms
from django.contrib.auth.models import Group
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from apps.alerts.models import Office

from . import policies
from .models import CALLSIGN_RE, E164_RE, User, UserOffice, UserPhone

STANDARD_ROLE = "standard"
_CALLSIGN = re.compile(CALLSIGN_RE)
_E164 = re.compile(E164_RE)


def normalize_phone(value):
    """Accept common US formats and +international; return E.164 or raise ValidationError."""
    raw = (value or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        number = "+" + digits
    elif len(digits) == 10:
        number = "+1" + digits
    elif len(digits) == 11 and digits.startswith("1"):
        number = "+" + digits
    else:
        number = "+" + digits
    if not _E164.match(number):
        raise forms.ValidationError(
            "Enter a phone number like 205-555-1234, or +44… for numbers outside the US."
        )
    return number


def clean_callsign(value, *, user=None, field="callsign"):
    callsign = (value or "").strip().upper()
    if not callsign:
        return None
    if not _CALLSIGN.match(callsign):
        raise forms.ValidationError("3–10 letters, digits or /, e.g. KD4ABC.")
    others = User.objects.filter(**{f"{field}__iexact": callsign})
    if user is not None and user.pk:
        others = others.exclude(pk=user.pk)
    if field == "callsign" and others.exists():
        raise forms.ValidationError("That callsign is already registered to another account.")
    return callsign


def _policy_label(doc):
    url = reverse("policy", args=[doc.slug])
    return format_html(
        'I have read and agree to the <a href="{}" target="_blank" rel="noopener">{}</a>',
        url,
        doc.title,
    )


class PolicyFieldsMixin:
    """Adds one required checkbox per current policy document (FR-103)."""

    def add_policy_fields(self, documents=None):
        self.policy_documents = policies.current_documents() if documents is None else documents
        for doc in self.policy_documents:
            if doc.slug == policies.PRIVACY:
                self.fields["privacy_version"] = forms.CharField(
                    widget=forms.HiddenInput, initial=doc.version, required=False
                )
            self.fields[f"policy_{doc.slug}"] = forms.BooleanField(
                required=True,
                label=_policy_label(doc),
                error_messages={"required": "You must agree to continue."},
            )

    def clean(self):
        data = super().clean()
        version = data.get("privacy_version")
        if any(d.slug == policies.PRIVACY and d.version != version for d in self.policy_documents):
            raise forms.ValidationError(
                "The privacy policy changed. Reload this page and review it before agreeing."
            )
        return data

    def policy_field_names(self):
        return [f"policy_{doc.slug}" for doc in self.policy_documents]


AGE_LABEL = "I am 13 years of age or older."


class SignupExtraForm(PolicyFieldsMixin, forms.Form):
    """Extra fields on both signup forms: email signup and "finish signing up" after a
    first Slack/Google/Microsoft sign-in."""

    first_name = forms.CharField(max_length=150, label="First name")
    last_name = forms.CharField(max_length=150, label="Last name")
    # Not "phone": allauth reserves that name for its own phone-login feature.
    phone_number = forms.CharField(
        max_length=24,
        label="Phone",
        help_text="An administrator may call to confirm your request.",
        widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}),
    )
    callsign = forms.CharField(
        max_length=10,
        required=False,
        label="Amateur radio callsign",
        widget=forms.TextInput(attrs={"style": "text-transform:uppercase"}),
    )
    age_attested = forms.BooleanField(
        required=True,
        label=AGE_LABEL,
        error_messages={"required": "You must be 13 or older to use this site."},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_policy_fields()

    def clean_callsign(self):
        return clean_callsign(self.cleaned_data.get("callsign"))

    def clean_phone_number(self):
        return normalize_phone(self.cleaned_data.get("phone_number"))

    def signup(self, request, user):
        """Called by allauth after the user row is created."""
        user.first_name = self.cleaned_data["first_name"].strip()
        user.last_name = self.cleaned_data["last_name"].strip()
        user.callsign = self.cleaned_data.get("callsign") or None
        user.age_attested_at = timezone.now()
        user.save()
        UserPhone.objects.get_or_create(
            user=user,
            number=self.cleaned_data["phone_number"],
            defaults={"is_primary": True, "created_by": user, "modified_by": user},
        )
        policies.record_acceptances(user, self.policy_documents, request)
        if request is not None and hasattr(request, "session"):
            request.session["policies_ok"] = True
        if user.approval_status == User.Approval.PENDING:
            from .approval import notify_new_request

            transaction.on_commit(lambda: notify_new_request(user))


class AgreeForm(PolicyFieldsMixin, forms.Form):
    """For accounts created before signup asked (e.g. the bootstrap admin)."""

    def __init__(self, *args, user, documents=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user.age_attested_at is None:
            self.fields["age_attested"] = forms.BooleanField(required=True, label=AGE_LABEL)
        self.add_policy_fields(documents)

    def save(self, request):
        if "age_attested" in self.fields:
            self.user.age_attested_at = timezone.now()
            self.user.save(update_fields=["age_attested_at", "modified_at"])
        policies.record_acceptances(self.user, self.policy_documents, request)


class DateInput(forms.DateInput):
    input_type = "date"


class ProfileForm(forms.ModelForm):
    # Wider than the column so a ZIP+4 can be typed; clean_zip_code keeps the 5 digits.
    zip_code = forms.CharField(
        required=False, max_length=10, label="ZIP code",
        widget=forms.TextInput(
            attrs={"inputmode": "numeric", "autocomplete": "postal-code", "maxlength": 10}
        ),
        help_text="Puts you on the map when your device's location isn't available and you "
        "haven't set a Home place. Only you see it.",
    )  # fmt: skip

    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "callsign",
            "gmrs_callsign",
            "dmr_id",
            "radio_id",
            "emergency_contact_name",
            "emergency_contact_phone",
            "spotter_training_first",
            "spotter_training_latest",
            "time_zone",
            "zip_code",
            "home_radar",
        ]
        labels = {
            "callsign": "Amateur radio callsign",
            "gmrs_callsign": "GMRS callsign",
            "dmr_id": "DMR ID",
            "radio_id": "Public safety radio ID",
            "emergency_contact_name": "Emergency contact name",
            "emergency_contact_phone": "Emergency contact phone",
            "spotter_training_first": "First SKYWARN spotter training",
            "spotter_training_latest": "Most recent spotter training",
            "zip_code": "ZIP code",
        }
        widgets = {
            "spotter_training_first": DateInput(),
            "spotter_training_latest": DateInput(),
            "callsign": forms.TextInput(attrs={"style": "text-transform:uppercase"}),
            "gmrs_callsign": forms.TextInput(attrs={"style": "text-transform:uppercase"}),
            "dmr_id": forms.TextInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
            "radio_id": forms.TextInput(attrs={"inputmode": "numeric", "pattern": "[0-9]*"}),
            "zip_code": forms.TextInput(
                attrs={"inputmode": "numeric", "autocomplete": "postal-code", "maxlength": 10}
            ),
        }
        help_texts = {
            "zip_code": "Puts you on the map when your device's location isn't available and "
            "you haven't set a Home place. Only you see it.",
            "dmr_id": "Your RadioID.net number, if you have one.",
            "gmrs_callsign": "Yours, or as immediate family on a license holder's callsign, "
            "the callsign with your unit number (e.g. WRQB638/2).",
            "radio_id": "Numeric unit or radio ID on a public safety system, if you have one.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        self.fields["last_name"].required = True
        self._time_zone_field()
        self._home_radar_field()
        needed = "Needed before submitting spotter reports or using net control."
        for name in ("emergency_contact_name", "emergency_contact_phone"):
            self.fields[name].hide_optional = True
            self.fields[name].help_text = needed

    def _time_zone_field(self):
        from apps.core import timezones
        from apps.reports import config

        default = config.get()["default_tz"]
        self.fields["time_zone"] = forms.ChoiceField(
            label="Time zone",
            required=False,
            choices=[("", f"Site default: {timezones.label(default)}"), *timezones.US_ZONES],
            help_text="The site shows times in this zone, and storm report times are "
            "entered in it.",
        )

    def _home_radar_field(self):
        from apps.alerts import auto_radar

        choices = auto_radar.site_choices()
        current = self.instance.home_radar
        if current and current not in dict(choices):  # a site since retired: keep it listed
            choices.append((current, current))
        self.fields["home_radar"] = forms.ChoiceField(
            label="Home radar",
            required=False,
            choices=[("", "Automatic"), *choices],
            help_text="The radar the map uses for single-site radar (reflectivity, "
            "velocity and the rest). Choosing one overrides the automatic choice "
            "everywhere. Automatic picks the radar nearest you: your live location or "
            "APRS position (if recent), else your Home place, else your primary CWA, "
            "else this site's CWA.",
        )

    def clean_callsign(self):
        return clean_callsign(self.cleaned_data.get("callsign"), user=self.instance)

    def _digits(self, name):
        value = (self.cleaned_data.get(name) or "").strip()
        if value and not value.isdigit():
            raise forms.ValidationError("Numbers only.")
        return value

    def clean_dmr_id(self):
        return self._digits("dmr_id")

    def clean_zip_code(self):
        value = (self.cleaned_data.get("zip_code") or "").strip()[:10]
        value = value.split("-")[0]  # ZIP+4 → ZIP
        if value and not (len(value) == 5 and value.isdigit()):
            raise forms.ValidationError("A 5-digit US ZIP code.")
        return value

    def save(self, commit=True):
        user = super().save(commit=False)
        if "zip_code" in self.changed_data or (user.zip_code and user.zip_location is None):
            from apps.core import zipcodes

            user.zip_location = zipcodes.resolve(user.zip_code) if user.zip_code else None
        if commit:
            user.save()
            self.save_m2m()
        return user

    def clean_radio_id(self):
        return self._digits("radio_id")

    def clean_gmrs_callsign(self):
        return clean_callsign(
            self.cleaned_data.get("gmrs_callsign"), user=self.instance, field="gmrs_callsign"
        )

    def clean_emergency_contact_phone(self):
        return normalize_phone(self.cleaned_data.get("emergency_contact_phone"))

    def clean(self):
        cleaned = super().clean()
        first, latest = (
            cleaned.get("spotter_training_first"),
            cleaned.get("spotter_training_latest"),
        )
        if first and latest and latest < first:
            self.add_error("spotter_training_latest", "Can't be before the first training.")
        return cleaned


class PhoneForm(forms.ModelForm):
    number = forms.CharField(max_length=24, label="Phone")

    class Meta:
        model = UserPhone
        fields = ["number", "kind", "is_primary"]
        labels = {"is_primary": "Primary"}

    def clean_number(self):
        return normalize_phone(self.cleaned_data.get("number"))


class BasePhoneFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        kept = [
            f
            for f in self.forms
            if f.cleaned_data and not f.cleaned_data.get("DELETE") and f.cleaned_data.get("number")
        ]
        numbers = [f.cleaned_data["number"] for f in kept]
        if len(numbers) != len(set(numbers)):
            raise forms.ValidationError("The same number is listed twice.")
        if sum(1 for f in kept if f.cleaned_data.get("is_primary")) > 1:
            raise forms.ValidationError("Mark only one phone as primary.")

    def save(self, commit=True):
        """Save, then make sure exactly one remaining phone is primary."""
        with transaction.atomic():
            # Clear primaries first so moving "primary" between rows doesn't trip the
            # one-primary constraint mid-save.
            if any(f.cleaned_data.get("is_primary") for f in self.forms if f.cleaned_data):
                UserPhone.objects.filter(user=self.instance).update(is_primary=False)
            saved = super().save(commit=commit)
            phones = UserPhone.objects.filter(user=self.instance)
            if phones.exists() and not phones.filter(is_primary=True).exists():
                first = phones.order_by("created_at").first()
                first.is_primary = True
                first.save(update_fields=["is_primary", "modified_at"])
        return saved


PhoneFormSet = forms.inlineformset_factory(
    User,
    UserPhone,
    form=PhoneForm,
    formset=BasePhoneFormSet,
    extra=1,
    can_delete=True,
    fk_name="user",
)


class OfficesForm(forms.Form):
    offices = forms.ModelMultipleChoiceField(
        queryset=Office.objects.filter(is_listed=True).order_by("code"),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Your NWS offices (CWAs)",
    )
    primary = forms.ModelChoiceField(
        queryset=Office.objects.filter(is_listed=True).order_by("code"),
        required=False,
        label="Primary CWA",
        empty_label="—",
    )

    def __init__(self, *args, user, **kwargs):
        self.user = user
        rows = UserOffice.objects.filter(user=user)
        kwargs.setdefault(
            "initial",
            {
                "offices": [r.office_id for r in rows],
                "primary": next((r.office_id for r in rows if r.is_primary), None),
            },
        )
        super().__init__(*args, **kwargs)
        self.fields["offices"].label_from_instance = lambda o: f"{o.code} — {o.name}"
        self.fields["primary"].label_from_instance = lambda o: f"{o.code} — {o.name}"

    def clean(self):
        cleaned = super().clean()
        offices, primary = list(cleaned.get("offices") or []), cleaned.get("primary")
        if primary and primary not in offices:
            offices.append(primary)
        if offices and not primary:
            primary = offices[0] if len(offices) == 1 else None
            if primary is None:
                self.add_error("primary", "Pick which of your CWAs is primary.")
        cleaned["offices"], cleaned["primary"] = offices, primary
        return cleaned

    def save(self):
        offices, primary = self.cleaned_data["offices"], self.cleaned_data["primary"]
        with transaction.atomic():
            UserOffice.objects.filter(user=self.user).exclude(office__in=offices).delete()
            UserOffice.objects.filter(user=self.user).update(is_primary=False)
            for office in offices:
                UserOffice.objects.update_or_create(
                    user=self.user,
                    office=office,
                    defaults={"is_primary": primary is not None and office.pk == primary.pk},
                )


class AddPersonForm(forms.Form):
    """Config -> Accounts: an administrator creates an (approved) account directly."""

    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    email = forms.EmailField()
    phone_number = forms.CharField(max_length=24, label="Phone")
    callsign = forms.CharField(max_length=10, required=False, label="Amateur radio callsign")

    def clean_email(self):
        from allauth.account.models import EmailAddress

        email = self.cleaned_data["email"].strip().lower()
        if (
            User.objects.filter(email__iexact=email).exists()
            or EmailAddress.objects.filter(email__iexact=email).exists()
        ):
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_phone_number(self):
        return normalize_phone(self.cleaned_data.get("phone_number"))

    def clean_callsign(self):
        return clean_callsign(self.cleaned_data.get("callsign"))

    def save(self, by):
        """Approved account with no password: the person signs in with Slack/Google/
        Microsoft using this email (matched only when the provider has verified it), or
        sets a password via "Forgot password"."""
        from allauth.account.adapter import get_adapter as get_account_adapter
        from allauth.account.models import EmailAddress

        data = self.cleaned_data
        with transaction.atomic():
            user = User(
                first_name=data["first_name"].strip(),
                last_name=data["last_name"].strip(),
                email=data["email"],
                callsign=data.get("callsign") or None,
                approval_status=User.Approval.APPROVED,
                approval_decided_by=by,
                approval_decided_at=timezone.now(),
                approval_note="Created by an administrator",
                onboarding_step="welcome",
                created_by=by,
                modified_by=by,
            )
            user.set_unusable_password()
            get_account_adapter().populate_username(None, user)
            user.save()
            EmailAddress.objects.create(user=user, email=data["email"], verified=True, primary=True)
            UserPhone.objects.create(
                user=user,
                number=data["phone_number"],
                is_primary=True,
                created_by=by,
                modified_by=by,
            )
            group = Group.objects.filter(name=STANDARD_ROLE).first()
            if group:
                user.groups.add(group)
        return user


class RejectForm(forms.Form):
    reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Kept with the account; not sent to the person.",
    )


class SharingForm(forms.Form):
    """FR-96: who sees each part of my profile (apps.accounts.sharing)."""

    profile_public = forms.BooleanField(
        required=False,
        label="Show my profile to other spotters (and list me in the spotter directory)",
        help_text="Off: other spotters see only your name and callsign. Officials still see "
        "what you share with officials.",
    )

    def __init__(self, *args, user, **kwargs):
        from . import sharing

        super().__init__(*args, **kwargs)
        self.user = user
        current = sharing.levels(user)
        self.initial.setdefault("profile_public", user.profile_public)
        for key, label, _ in sharing.FIELDS:
            self.fields[f"share_{key}"] = forms.ChoiceField(
                label=label, choices=sharing.LEVELS, initial=current[key],
                required=False,  # a form from before a line was added keeps that line as is
                widget=forms.Select(attrs={"class": "share-level"}),
            )  # fmt: skip

    def rows(self):
        return [self[name] for name in self.fields if name.startswith("share_")]

    def save(self):
        from . import sharing

        user = self.user
        user.profile_public = self.cleaned_data["profile_public"]
        current = sharing.levels(user)
        user.profile_sharing = {
            key: self.cleaned_data.get(f"share_{key}") or current[key]
            for key, _, _ in sharing.FIELDS
        }
        user.save(update_fields=["profile_public", "profile_sharing", "modified_at"])


class DeactivateForm(forms.Form):
    """FR-119: deactivate my own account (an administrator can reactivate it)."""

    confirm = forms.BooleanField(
        label="I understand I can't sign in again until an administrator reactivates my account."
    )
