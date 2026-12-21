from django import forms
from django.contrib import admin
from django.contrib.gis.geos import Point

from .models import (
    ChecklistTemplate,
    ChecklistTemplateItem,
    DispositionReason,
    LogEntry,
    NcsShift,
    Net,
    NetReport,
    NetType,
    Organization,
    Repeater,
    Station,
)


class AuditAdmin(admin.ModelAdmin):
    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.modified_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(Organization)
class OrganizationAdmin(AuditAdmin):
    list_display = ["name", "short_name", "is_active"]
    list_filter = ["is_active"]
    search_fields = ["name", "short_name"]
    exclude = ["created_by", "modified_by"]


class RepeaterForm(forms.ModelForm):
    """Latitude/longitude boxes instead of a map widget (no third-party map scripts in the
    admin)."""

    latitude = forms.FloatField(required=False, min_value=-90, max_value=90)
    longitude = forms.FloatField(required=False, min_value=-180, max_value=180)

    class Meta:
        model = Repeater
        fields = [
            "callsign",
            "frequency_mhz",
            "offset_khz",
            "tone_type",
            "tone",
            "city",
            "state",
            "organization",
            "notes",
            "is_active",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.location is not None:
            self.fields["latitude"].initial = round(self.instance.location.y, 5)
            self.fields["longitude"].initial = round(self.instance.location.x, 5)

    def clean_callsign(self):
        return self.cleaned_data["callsign"].strip().upper()

    def clean(self):
        data = super().clean()
        lat, lon = data.get("latitude"), data.get("longitude")
        if (lat is None) != (lon is None):
            raise forms.ValidationError("Give both latitude and longitude, or neither.")
        if data.get("tone_type") not in (None, "none") and not data.get("tone"):
            self.add_error("tone", "Give the tone for CTCSS or DCS.")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        lat, lon = self.cleaned_data.get("latitude"), self.cleaned_data.get("longitude")
        obj.location = Point(lon, lat, srid=4326) if lat is not None else None
        if obj.tone_type == "none":
            obj.tone = ""
        if commit:
            obj.save()
        return obj


@admin.register(Repeater)
class RepeaterAdmin(AuditAdmin):
    form = RepeaterForm
    list_display = [
        "callsign",
        "frequency_mhz",
        "offset_khz",
        "tone_type",
        "tone",
        "city",
        "state",
        "organization",
        "on_map",
        "last_used_at",
        "last_used_via",
        "last_used_by",
        "is_active",
    ]
    readonly_fields = ["last_used_at", "last_used_via", "last_used_by"]
    list_filter = ["is_active", "organization", "state"]
    search_fields = ["callsign", "city", "notes"]

    @admin.display(boolean=True, description="On map")
    def on_map(self, obj):
        return obj.location is not None


@admin.register(DispositionReason)
class DispositionReasonAdmin(AuditAdmin):
    list_display = ["label", "applies_to", "code", "note_required", "is_active", "sort"]
    list_editable = ["note_required", "is_active", "sort"]
    list_filter = ["applies_to", "is_active"]
    exclude = ["created_by", "modified_by"]


@admin.register(NetType)
class NetTypeAdmin(AuditAdmin):
    list_display = ["label", "code", "is_active", "sort"]
    list_editable = ["is_active", "sort"]
    exclude = ["created_by", "modified_by"]

    def has_delete_permission(self, request, obj=None):
        # Past nets keep their type: retire a type by unticking Active.
        return obj is None or not obj.nets.exists()


class ChecklistItemInline(admin.TabularInline):
    model = ChecklistTemplateItem
    extra = 1


@admin.register(ChecklistTemplate)
class ChecklistTemplateAdmin(AuditAdmin):
    list_display = ["name", "organization"]
    inlines = [ChecklistItemInline]
    exclude = ["created_by", "modified_by"]


class ReadOnlyInline(admin.TabularInline):
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class ShiftInline(ReadOnlyInline):
    model = NcsShift
    fields = ["callsign", "user", "how", "started_at", "ended_at"]


class StationInline(ReadOnlyInline):
    model = Station
    fields = ["callsign", "name", "status", "location_text", "checked_in_at", "checked_out_at"]


class QueueInline(ReadOnlyInline):
    model = NetReport
    fields = [
        "report",
        "added",
        "added_at",
        "disposition",
        "reason",
        "disposition_note",
    ]


class LogInline(ReadOnlyInline):
    model = LogEntry
    fields = ["at", "kind", "station_callsign", "to_station", "text"]


@admin.register(Net)
class NetAdmin(AuditAdmin):
    """Nets are run from the net control page; here they're for looking back (and fixing
    the name or notes). The log is read-only."""

    list_display = ["name", "status", "organization", "activated_at", "secured_at"]
    list_filter = ["status", "organization"]
    search_fields = ["name", "notes"]
    date_hierarchy = "activated_at"
    fields = [
        "name",
        "organization",
        "status",
        "activated_at",
        "activated_by",
        "secured_at",
        "secured_by",
        "opened_under",
        "offices",
        "repeaters",
        "notes",
    ]
    readonly_fields = [
        "status",
        "activated_at",
        "activated_by",
        "secured_at",
        "secured_by",
        "opened_under",
    ]
    inlines = [ShiftInline, StationInline, QueueInline, LogInline]

    def has_add_permission(self, request):
        return False
