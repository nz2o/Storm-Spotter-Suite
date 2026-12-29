import re

from django import forms
from django.core.validators import MaxValueValidator, MinValueValidator

from apps.alerts.models import EventType, NwwsConfig, SpcProduct
from apps.core.crypto import encrypt
from apps.slack.models import SPC_CATEGORY_CHOICES, DeliveryMethod, RelayStream

SECRET_HELP = "Stored encrypted. Leave blank to keep the current value."  # noqa: S105


class SlackConfigForm(forms.Form):
    delivery_method = forms.ChoiceField(choices=DeliveryMethod.choices, widget=forms.RadioSelect)
    bot_token = forms.CharField(
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off", "placeholder": "xoxb-…"}),
        help_text=SECRET_HELP,
    )

    def clean_bot_token(self):
        token = self.cleaned_data["bot_token"].strip()
        if token and not token.startswith("xoxb-"):
            raise forms.ValidationError("A bot token starts with xoxb-.")
        return token

    def save(self, config, user):
        config.delivery_method = self.cleaned_data["delivery_method"]
        if self.cleaned_data["bot_token"]:
            config.bot_token_encrypted = encrypt(self.cleaned_data["bot_token"])
            config.team_id = config.team_name = config.bot_user_id = ""
        config.modified_by = user
        config.save()


class NwwsConfigForm(forms.Form):
    is_enabled = forms.BooleanField(
        required=False,
        label="Use NWWS-OI for short-duration warnings (api.weather.gov stays the fallback)",
    )
    username = forms.CharField(required=False, max_length=100, label="NWWS-OI username")
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
        label="Password",
        help_text=SECRET_HELP,
    )
    server = forms.CharField(
        max_length=100,
        initial="nwws-oi.weather.gov",
        help_text="nwws-oi.weather.gov (either site), or nwws-oi-md.weather.gov / "
        "nwws-oi-co.weather.gov to pin one.",
    )
    text_first = forms.BooleanField(
        required=False,
        label="Post the text first, add the map a few seconds later",
        help_text="Bot delivery: a new warning from NWWS-OI is posted the moment it arrives "
        "and its map (2–3 s to draw) is edited in after. Off: the post waits for the map. "
        "Webhooks can't edit, so they always wait.",
    )

    def clean_username(self):
        value = self.cleaned_data["username"].strip()
        if "@" in value:
            value = value.split("@", 1)[0]  # the user part of user@nwws-oi.weather.gov
        return value

    def clean_server(self):
        value = self.cleaned_data["server"].strip().lower()
        if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", value):
            raise forms.ValidationError("A host name, e.g. nwws-oi.weather.gov.")
        return value

    def clean(self):
        data = super().clean()
        config = NwwsConfig.get()
        has_password = bool(data.get("password") or config.password_encrypted)
        if data.get("is_enabled") and not (data.get("username") and has_password):
            raise forms.ValidationError("Enter the NWWS-OI username and password to switch it on.")
        return data

    def save(self, config, user):
        config.is_enabled = self.cleaned_data["is_enabled"]
        config.username = self.cleaned_data["username"]
        config.server = self.cleaned_data["server"]
        config.text_first = self.cleaned_data["text_first"]
        if self.cleaned_data["password"]:
            config.password_encrypted = encrypt(self.cleaned_data["password"])
        config.modified_by = user
        config.save()


PRODUCT_TYPE_CHOICES = {
    RelayStream.Code.ALERTS: [
        ("HWO", "Hazardous Weather Outlook (HWO)"),
        ("FTM", "Free Text Messages (FTM), e.g. radar outages / returns to service"),
        ("PNS", "Public Information Statements (PNS), e.g. damage surveys, outages"),
    ],
    RelayStream.Code.LSR: [("LSR", "Local Storm Reports (LSR)")],
    RelayStream.Code.SPOTTER: [],
    RelayStream.Code.SPC: SpcProduct.Kind.choices,
}


# Streams about one CWA (alerts, LSRs, spotter reports), as opposed to national (SPC).
CWA_STREAMS = (RelayStream.Code.ALERTS, RelayStream.Code.LSR, RelayStream.Code.SPOTTER)


class StreamForm(forms.Form):
    is_enabled = forms.BooleanField(required=False, label="Enabled")
    channel_id = forms.CharField(
        required=False,
        max_length=20,
        label="Channel ID (bot mode)",
        help_text="In Slack: channel details → copy the ID at the bottom (e.g. C0123ABCD).",
    )
    webhook_url = forms.CharField(
        required=False,
        label="Webhook URL (webhook mode)",
        widget=forms.PasswordInput(
            attrs={"autocomplete": "off", "placeholder": "https://hooks.slack.com/…"}
        ),
        help_text=SECRET_HELP,
    )
    product_types = forms.MultipleChoiceField(
        required=False, widget=forms.CheckboxSelectMultiple, label="Text products"
    )
    spc_min_category = forms.ChoiceField(
        choices=SPC_CATEGORY_CHOICES,
        required=False,
        label="Minimum Day 1–3 risk over your CWAs",
        help_text="General thunderstorms = post any convective outlook that touches your CWAs.",
    )
    event_types = forms.ModelMultipleChoiceField(
        queryset=EventType.objects.filter(is_active=True).order_by("name"),
        required=False,
        widget=forms.SelectMultiple(attrs={"size": 10, "class": "event-types"}),
        label="Only these alert types (none selected = all)",
    )

    include_report_link = forms.BooleanField(
        required=False,
        label="Add a “📝 Report what you see” link to each alert post",
        help_text="Opens the spotter report form tied to that alert (signed-in, approved users).",
    )
    split_by_cwa = forms.BooleanField(
        required=False,
        # Shows the per-CWA channel rows while ticked (actions.js, data-shows): no inline
        # script, so it still works after htmx swaps the card in under the CSP.
        widget=forms.CheckboxInput(attrs={"data-shows": ".cwa-split"}),
        label="Split by CWA: a separate channel for each CWA",
        help_text="Each CWA's posts go to its own channel below; a CWA left blank uses the "
        "channel above.",
    )

    def __init__(self, *args, stream, **kwargs):
        super().__init__(*args, **kwargs)
        self.stream = stream
        self.cwa_rows = []
        if stream.code in CWA_STREAMS:
            self._add_cwa_fields()
        else:
            del self.fields["split_by_cwa"]
        self.fields["product_types"].choices = PRODUCT_TYPE_CHOICES[stream.code]
        if stream.code != RelayStream.Code.ALERTS:
            del self.fields["event_types"]
            del self.fields["include_report_link"]
        if stream.code != RelayStream.Code.SPC:
            del self.fields["spc_min_category"]
        if not PRODUCT_TYPE_CHOICES[stream.code]:
            del self.fields["product_types"]

    def _add_cwa_fields(self):
        """FR-151: a channel and a webhook field for each selected CWA."""
        from apps.alerts.models import Office
        from apps.slack.models import RelayStreamOffice

        own = {r.office_id: r for r in RelayStreamOffice.objects.filter(stream=self.stream)}
        for office in Office.objects.filter(is_selected=True).order_by("-is_primary", "code"):
            row = own.get(office.code)
            ch, wh = f"cwa_{office.code}_channel", f"cwa_{office.code}_webhook"
            self.fields[ch] = forms.CharField(
                required=False, max_length=20, label=f"{office.code} channel ID",
                initial=row.channel_id if row else "",
                widget=forms.TextInput(attrs={"placeholder": "Same as above"}),
            )  # fmt: skip
            self.fields[wh] = forms.CharField(
                required=False, label=f"{office.code} webhook URL",
                widget=forms.PasswordInput(
                    attrs={"autocomplete": "off", "placeholder": "Same as above"}
                ),
            )  # fmt: skip
            self.cwa_rows.append(
                {"office": office, "channel": self[ch], "webhook": self[wh],
                 "has_webhook": bool(row and row.webhook_url_encrypted)}
            )  # fmt: skip

    @staticmethod
    def _channel(value):
        value = (value or "").strip().upper()
        if value and value[:1] not in "CG":
            raise forms.ValidationError("Channel IDs start with C (or G for private channels).")
        return value

    @staticmethod
    def _webhook(value):
        value = (value or "").strip()
        if value and not value.startswith("https://hooks.slack.com/"):
            raise forms.ValidationError("Expected a https://hooks.slack.com/ URL.")
        return value

    def clean_channel_id(self):
        return self._channel(self.cleaned_data["channel_id"])

    def clean_webhook_url(self):
        return self._webhook(self.cleaned_data["webhook_url"])

    def clean(self):
        data = super().clean()
        for row in self.cwa_rows:
            for key, check in (("channel", self._channel), ("webhook", self._webhook)):
                name = row[key].name
                try:
                    data[name] = check(data.get(name))
                except forms.ValidationError as exc:
                    self.add_error(name, exc)
        return data

    def _save_cwa(self, user):
        from apps.slack.models import RelayStreamOffice

        for row in self.cwa_rows:
            code = row["office"].code
            channel = self.cleaned_data.get(row["channel"].name, "")
            webhook = self.cleaned_data.get(row["webhook"].name, "")
            own = RelayStreamOffice.objects.filter(stream=self.stream, office_id=code).first()
            if own is None:
                if not channel and not webhook:
                    continue
                own = RelayStreamOffice(stream=self.stream, office_id=code, created_by=user)
            own.channel_id = channel
            if webhook:
                own.webhook_url_encrypted = encrypt(webhook)
            own.modified_by = user
            own.save()

    def save(self, user, now):
        stream = self.stream
        enabling = self.cleaned_data["is_enabled"] and not stream.is_enabled
        stream.is_enabled = self.cleaned_data["is_enabled"]
        if enabling:
            stream.baseline_at = now  # baseline silently: don't post what's already active
        stream.channel_id = self.cleaned_data["channel_id"]
        if self.cleaned_data["webhook_url"]:
            stream.webhook_url_encrypted = encrypt(self.cleaned_data["webhook_url"])
        if "product_types" in self.fields:
            stream.product_types = self.cleaned_data["product_types"]
        if "spc_min_category" in self.fields:
            stream.spc_min_category = self.cleaned_data["spc_min_category"] or "TSTM"
        if "include_report_link" in self.fields:
            stream.include_report_link = self.cleaned_data["include_report_link"]
        if "split_by_cwa" in self.fields:
            stream.split_by_cwa = self.cleaned_data["split_by_cwa"]
            self._save_cwa(user)
        stream.modified_by = user
        stream.save()
        if "event_types" in self.fields:
            stream.event_types.set(self.cleaned_data["event_types"])
        return enabling


class AddOfficeForm(forms.Form):
    code = forms.RegexField(
        regex=r"^[A-Za-z]{3}$",
        label="Office code",
        widget=forms.TextInput(attrs={"placeholder": "BMX", "maxlength": 3, "size": 5}),
        error_messages={"invalid": "Use the 3-letter NWS office code, e.g. BMX."},
    )


class EventTypeForm(forms.ModelForm):
    """Per-event-type emoji (FR-112) and map colour (FR-88)."""

    class Meta:
        model = EventType
        fields = ["emoji", "color_hex", "map_mode", "is_active"]
        widgets = {
            "emoji": forms.TextInput(attrs={"size": 6, "maxlength": 32, "class": "emoji"}),
            "color_hex": forms.TextInput(attrs={"type": "color"}),
        }
        labels = {"color_hex": "Map colour", "map_mode": "Map shows", "is_active": "In filters"}

    def clean_color_hex(self):
        value = (self.cleaned_data.get("color_hex") or "").strip().upper()
        if value and not re.fullmatch(r"#[0-9A-F]{6}", value):
            raise forms.ValidationError("Use a colour like #FF0000.")
        return value

    def save(self, user, commit=True):
        event = super().save(commit=False)
        event.modified_by = user
        if commit:
            event.save()
        return event


class TestMessageForm(forms.Form):
    """Config → Slack Streams → Test messages: pick any Slack message type and send a
    marked test."""

    category = forms.ChoiceField(widget=forms.RadioSelect, label="Message type")
    event_type = forms.ModelChoiceField(
        queryset=EventType.objects.order_by("name"),
        required=False,
        label="NWS event type",
        widget=forms.Select(attrs={"size": 8, "class": "event-types"}),
    )
    variant = forms.ChoiceField(
        choices=[
            ("new", "New"),
            ("updated", "Updated"),
            ("cancelled", "Cancelled"),
            ("expired", "Expired"),
        ],
        required=False,
        initial="new",
        label="Show it as",
    )
    product_type = forms.ChoiceField(required=False, label="Text product")
    corrected = forms.BooleanField(required=False, label="Show as a correction")
    spc_kind = forms.ChoiceField(
        choices=SpcProduct.Kind.choices, required=False, label="SPC product"
    )
    stream = forms.ChoiceField(
        choices=[("", "The stream this type normally uses"), *RelayStream.Code.choices],
        required=False,
        label="Send to",
    )
    office = forms.ChoiceField(required=False, label="For CWA")

    def __init__(self, *args, **kwargs):
        from apps.alerts.lsr import TEXT_PRODUCT_TYPES
        from apps.alerts.models import Office
        from apps.slack.testing import CATEGORIES

        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [(k, v[0]) for k, v in CATEGORIES.items()]
        offices = Office.objects.filter(is_selected=True).order_by("-is_primary", "code")
        self.fields["office"].choices = [
            (o.code, f"{o.code} — {o.name}" + (" (primary)" if o.is_primary else ""))
            for o in offices
        ]
        self.fields["product_type"].choices = [
            (k, f"{v} ({k})") for k, v in TEXT_PRODUCT_TYPES.items()
        ]

    def clean(self):
        data = super().clean()
        if data.get("category") == "alert" and not data.get("event_type"):
            self.add_error("event_type", "Choose an event type.")
        return data

    def options(self):
        data = self.cleaned_data
        return {
            "event_type": data["event_type"].id if data.get("event_type") else None,
            "variant": data.get("variant") or "new",
            "product_type": data.get("product_type") or "HWO",
            "corrected": data.get("corrected"),
            "spc_kind": data.get("spc_kind") or "D1",
        }


# --- Sign-in -------------------------------------------------------------------------------


class SigninProviderForm(forms.Form):
    enabled = forms.BooleanField(required=False, label="Offer this sign-in option")
    client_id = forms.CharField(required=False, max_length=200, label="Client ID")
    client_secret = forms.CharField(
        required=False,
        label="Client secret",
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
        help_text=SECRET_HELP,
    )
    tenant = forms.CharField(
        required=False,
        max_length=100,
        label="Tenant",
        help_text=(
            "common = any Microsoft account; organizations = work/school only; or your tenant ID."
        ),
    )

    def __init__(self, *args, config, **kwargs):
        self.config = config
        kwargs.setdefault(
            "initial",
            {"enabled": config.enabled, "client_id": config.client_id, "tenant": config.tenant},
        )
        super().__init__(*args, **kwargs)
        if config.provider.id != "microsoft":
            del self.fields["tenant"]

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("enabled"):
            if not cleaned.get("client_id"):
                self.add_error("client_id", "Needed to turn this on.")
            if not cleaned.get("client_secret") and not self.config.has_secret:
                self.add_error("client_secret", "Needed to turn this on.")
        return cleaned


class TrustedWorkspaceForm(forms.Form):
    team_id = forms.CharField(
        max_length=20,
        label="Workspace ID",
        help_text=(
            "Starts with T, e.g. T0123ABCD (in Slack: workspace menu → Settings → About, "
            "or the browser URL)."
        ),
    )
    label = forms.CharField(max_length=100, required=False, label="Name")

    def clean_team_id(self):
        from apps.accounts.signin import TEAM_ID_RE

        value = self.cleaned_data["team_id"].strip().upper()
        if not TEAM_ID_RE.match(value):
            raise forms.ValidationError("A Slack workspace ID looks like T0123ABCD.")
        return value


# --- Accounts ------------------------------------------------------------------------------


class AccountNotifyForm(forms.Form):
    channel_id = forms.CharField(
        required=False,
        max_length=20,
        label="Channel ID (bot mode)",
        help_text="Invite the bot to that channel first. Blank = no Slack notice in bot mode.",
    )
    webhook_url = forms.CharField(
        required=False,
        label="Webhook URL (webhook mode)",
        widget=forms.PasswordInput(
            attrs={"autocomplete": "off", "placeholder": "https://hooks.slack.com/…"}
        ),
        help_text=SECRET_HELP,
    )
    clear_webhook = forms.BooleanField(required=False, label="Remove the saved webhook URL")

    def clean_webhook_url(self):
        url = self.cleaned_data["webhook_url"].strip()
        if url and not url.startswith("https://hooks.slack.com/"):
            raise forms.ValidationError("A Slack webhook URL starts with https://hooks.slack.com/")
        return url


class PrivacyPolicyForm(forms.Form):
    revision = forms.CharField(widget=forms.HiddenInput)
    markdown = forms.CharField(
        label="Privacy policy (Markdown)",
        max_length=100000,
        widget=forms.Textarea(attrs={"rows": 22, "class": "mono"}),
    )

    def clean_markdown(self):
        from django.utils.html import strip_tags

        from apps.accounts.policies import render_markdown

        text = self.cleaned_data["markdown"].replace("\r\n", "\n") + "\n"
        if not strip_tags(render_markdown(text)).strip():
            raise forms.ValidationError("Enter policy text that readers can see.")
        return text


class PrivacyContactForm(forms.Form):
    """Config → Accounts → Privacy requests (privacy policy, "Accountability")."""

    name = forms.CharField(
        required=False,
        max_length=100,
        label="Name",
        help_text='A person, role or group, e.g. "Jane Smith" or "Club privacy officer".',
    )
    email = forms.EmailField(required=False, label="Email")

    def clean(self):
        data = super().clean()
        if data.get("name", "").strip() and not data.get("email"):
            self.add_error("email", "Give an email address people can write to.")
        return data


class ReportSettingsForm(forms.Form):
    """Config → Reports: geocoding of typed locations, default time zone, editing (FR-66)."""

    geocoders = forms.ChoiceField(
        label="Look up typed locations with",
        help_text="Cross streets and landmarks are put on the map (as approximate) when a "
        "geocoder finds them. The US Census geocoder is best at street addresses; OpenStreetMap "
        "Nominatim at landmarks and places (it allows 1 lookup a second).",
    )
    default_tz = forms.ChoiceField(
        label="Default time zone",
        help_text="The site shows times in this zone, and report times are entered in it, "
        "unless a person sets their own on their profile. Signed-out visitors see it too.",
    )

    edit_minutes = forms.TypedChoiceField(
        label="Spotters can edit their own report for",
        coerce=int,
        required=False,
        empty_value=None,
        help_text="After sending it. A report in a net also locks when net control secures "
        "the net, whichever comes first. Nobody can delete their own report.",
    )
    edit_after_disposition = forms.ChoiceField(
        label="Once net control has relayed, not relayed or rejected a report",
        required=False,
    )
    lookups_per_minute = forms.IntegerField(
        label="Address look-ups per person per minute",
        required=False,
        help_text="On the report form (checking a typed location on the map) and in Profile → "
        "My places, each counted on its own. Over it, the form says to wait a minute. Keeps "
        "one device from using up the free geocoders' allowance. Default 30.",
    )
    reports_per_hour = forms.IntegerField(
        label="Reports a person can send per hour",
        required=False,
        help_text="Past it, the report waits on their device and is retried. Default 30.",
    )

    def __init__(self, *args, **kwargs):
        from apps.core import timezones
        from apps.reports import config

        super().__init__(*args, **kwargs)
        for key, (low, high) in config.LIMIT_RANGES.items():
            field = self.fields[key]
            field.min_value, field.max_value = low, high
            field.validators += [MinValueValidator(low), MaxValueValidator(high)]
            field.widget.attrs.update(min=low, max=high)
        self.fields["edit_minutes"].choices = list(config.EDIT_MINUTES.items())
        self.fields["edit_after_disposition"].choices = list(config.EDIT_AFTER_DISPOSITION.items())
        self.fields["geocoders"].choices = list(config.GEOCODER_ORDERS.items())
        self.fields["default_tz"].choices = [
            (name, timezones.label(name)) for name, _ in timezones.US_ZONES
        ]


class NetSettingsForm(forms.Form):
    """Config → Nets."""

    start_rule = forms.ChoiceField(
        label="Who may start a net without the Net control role",
        help_text="People with the Net control role (and administrators) can always start a "
        "net and take over NCS. Everyone needs an approved account and a complete profile; "
        "an amateur radio net needs a callsign they may use (their own or an authorized "
        "one), a GMRS net a GMRS callsign.",
    )
    poll_seconds = forms.TypedChoiceField(
        label="Net control screen refresh",
        coerce=int,
        help_text="How often open net pages check for changes. Unchanged checks are tiny.",
    )
    recent_checkouts = forms.IntegerField(
        label="Checked-out stations listed", min_value=0, max_value=50
    )
    id_minutes = forms.TypedChoiceField(
        label="Station ID reminder (amateur radio nets)",
        coerce=int,
        help_text="Net control's countdown to the next station identification (FCC rules: "
        "every 10 minutes). Pressing Station ID logs it and restarts the countdown.",
    )
    gmrs_id_minutes = forms.TypedChoiceField(
        label="Station ID reminder (GMRS nets)",
        coerce=int,
        help_text="FCC rules: every 15 minutes. Chat nets have no station ID.",
    )
    notice_stream = forms.ChoiceField(
        label="Net notices go to",
        required=False,
        help_text="Post to this relay stream's Slack channel (Config → Slack Streams) when "
        "someone opens a net (as net control, or under a watch or warning) or takes NCS of "
        "a scheduled net waiting for one, with a link to join; when a net is secured or "
        "cancelled; and when a scheduled net is cancelled ahead or put back on.",
    )
    regulars_days = forms.TypedChoiceField(
        label="Regulars drop off after",
        coerce=int,
        required=False,
        empty_value=None,
        help_text="Net control's Regulars list: people who checked in to earlier nets of "
        "the same type and organization, held on the same repeater, frequency or channel, "
        "for a one-click check-in. Someone who hasn't checked in for this "
        "long leaves the list. Net control can change it for their own net on the net "
        "screen.",
    )

    def __init__(self, *args, **kwargs):
        from apps.nets import config

        super().__init__(*args, **kwargs)
        self.fields["start_rule"].choices = list(config.START_RULES.items())
        self.fields["poll_seconds"].choices = [(s, f"every {s} s") for s in config.POLL_SECONDS]
        self.fields["notice_stream"].choices = [("", "Off")] + [
            (s.code, s.get_code_display()) for s in RelayStream.objects.order_by("code")
        ]
        self.fields["regulars_days"].choices = [(d, f"{d} days") for d in config.REGULARS_DAYS]
        for key in ("id_minutes", "gmrs_id_minutes"):
            self.fields[key].choices = [
                (m, f"every {m} minutes" if m else "Off") for m in config.ID_MINUTES
            ]


class PhotoSettingsForm(forms.Form):
    """Config → Photos (FR-56, FR-105, FR-117; owner decisions 2026-12-04)."""

    enabled = forms.BooleanField(
        required=False,
        label="Spotters can attach photos and photo links to storm reports",
        help_text="Off: the report form has no photo section; existing photos stay visible.",
    )
    storage = forms.ChoiceField(
        label="Store uploaded photos on",
        help_text="Each photo remembers where it was stored, so switching later keeps older "
        "photos working as long as the old storage stays available.",
    )
    s3_bucket = forms.CharField(required=False, max_length=63, label="Bucket")
    s3_region = forms.CharField(
        required=False, max_length=40, label="Region", help_text="e.g. us-east-1; blank for MinIO."
    )
    s3_endpoint = forms.RegexField(
        regex=r"^https?://[A-Za-z0-9.\-]+(:[0-9]{1,5})?/?$",
        error_messages={"invalid": "Enter http(s)://host or http(s)://host:port."},
        required=False,
        max_length=300,
        label="Endpoint URL",
        help_text="Blank for AWS. For others, e.g. https://s3.us-west-004.backblazeb2.com or "
        "http://minio:9000.",
    )
    s3_prefix = forms.CharField(
        required=False, max_length=100, label="Folder (key prefix) in the bucket"
    )
    s3_addressing = forms.ChoiceField(label="Addressing style")
    s3_access_key = forms.CharField(required=False, max_length=128, label="Access key ID")
    s3_secret = forms.CharField(
        required=False,
        label="Secret access key",
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
        help_text=SECRET_HELP,
    )
    serve = forms.ChoiceField(
        label="Show S3 photos to people",
        help_text="Either way, the site checks who may see a photo first. The bucket should "
        "stay private.",
    )
    max_px = forms.TypedChoiceField(
        label="Shrink photos to at most",
        coerce=int,
        help_text="Every photo is turned upright and has its metadata (location, camera, "
        "serial number) removed. Its own time and location are kept for net control and "
        "public safety.",
    )
    keep_original = forms.BooleanField(
        required=False,
        label="Also keep the file exactly as sent",
        help_text="Metadata included, so only net control, public safety and moderators can "
        "download it. Uses more storage.",
    )
    max_mb = forms.TypedChoiceField(label="Largest photo accepted", coerce=int)
    max_photos = forms.TypedChoiceField(label="Photos per report", coerce=int)
    url_mode = forms.ChoiceField(
        label="Photo links (up to 5 a report)",
        help_text="Copies are only fetched from public internet addresses, up to the size "
        "above, and processed like uploads.",
    )
    slack_photos = forms.ChoiceField(
        label="Photos in Slack",
        help_text="Uploaded photos (not links) appear in the report's Slack post. With the bot, "
        "they're uploaded to Slack and removed again if a moderator hides them. With a "
        "webhook, Slack shows them from an unlisted link on this site that stops working "
        "when a photo is hidden; photos arriving after the post come in one follow-up "
        "message.",
    )
    share_days = forms.TypedChoiceField(
        label="Share links work for",
        coerce=int,
        help_text="Any approved user can make a link that shows one report and its photos "
        "without signing in. Applies to new links.",
    )

    def __init__(self, *args, has_secret=False, **kwargs):
        from apps.reports import photo_config as pc

        super().__init__(*args, **kwargs)
        self.has_secret = has_secret
        for name, choices in pc.CHOICES.items():
            self.fields[name].choices = list(choices.items())

    def clean_s3_prefix(self):
        return self.cleaned_data["s3_prefix"].strip().strip("/")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("storage") == "s3":
            if not cleaned.get("s3_bucket"):
                self.add_error("s3_bucket", "Needed for S3 storage.")
            if not cleaned.get("s3_access_key"):
                self.add_error("s3_access_key", "Needed for S3 storage.")
            if not cleaned.get("s3_secret") and not self.has_secret:
                self.add_error("s3_secret", "Needed for S3 storage.")
        return cleaned
