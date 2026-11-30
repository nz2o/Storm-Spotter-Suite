import re

from django import forms

from apps.alerts.models import EventType, SpcProduct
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
    spc_reissue_mode = forms.ChoiceField(
        choices=RelayStream.SpcReissue.choices,
        required=False,
        label="When SPC reissues an outlook already posted",
    )
    event_types = forms.ModelMultipleChoiceField(
        queryset=EventType.objects.filter(is_active=True).order_by("name"),
        required=False,
        widget=forms.SelectMultiple(attrs={"size": 10, "class": "event-types"}),
        label="Only these alert types (none selected = all)",
    )

    def __init__(self, *args, stream, **kwargs):
        super().__init__(*args, **kwargs)
        self.stream = stream
        self.fields["product_types"].choices = PRODUCT_TYPE_CHOICES[stream.code]
        if stream.code != RelayStream.Code.ALERTS:
            del self.fields["event_types"]
        if stream.code != RelayStream.Code.SPC:
            del self.fields["spc_min_category"]
            del self.fields["spc_reissue_mode"]
        if not PRODUCT_TYPE_CHOICES[stream.code]:
            del self.fields["product_types"]

    def clean_channel_id(self):
        value = self.cleaned_data["channel_id"].strip().upper()
        if value and value[:1] not in "CG":
            raise forms.ValidationError("Channel IDs start with C (or G for private channels).")
        return value

    def clean_webhook_url(self):
        value = self.cleaned_data["webhook_url"].strip()
        if value and not value.startswith("https://hooks.slack.com/"):
            raise forms.ValidationError("Expected a https://hooks.slack.com/ URL.")
        return value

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
        if "spc_reissue_mode" in self.fields:
            stream.spc_reissue_mode = (
                self.cleaned_data["spc_reissue_mode"] or RelayStream.SpcReissue.NEW_POST
            )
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
    """Config → Test messages: pick any Slack message type and send a marked test."""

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

    def __init__(self, *args, **kwargs):
        from apps.alerts.lsr import TEXT_PRODUCT_TYPES
        from apps.slack.testing import CATEGORIES

        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [(k, v[0]) for k, v in CATEGORIES.items()]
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
