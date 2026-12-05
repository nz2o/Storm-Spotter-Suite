from django.contrib import admin

from .models import (
    CasualtyReport,
    ContentFlag,
    HazardType,
    Observation,
    ReportEdit,
    SpotterReport,
)


def _is_administrator(user):
    return user.is_superuser or user.groups.filter(name="administrator").exists()


class ObservationInline(admin.TabularInline):
    model = Observation
    extra = 0
    fields = ["kind", "value", "value2", "method", "beaufort", "detail", "qualifier", "description"]


class CasualtyInline(admin.StackedInline):
    """Injuries / fatalities: administrators only (never posted or public)."""

    model = CasualtyReport
    extra = 0
    can_delete = False

    def has_view_permission(self, request, obj=None):
        return _is_administrator(request.user)

    def has_change_permission(self, request, obj=None):
        return _is_administrator(request.user)

    def has_add_permission(self, request, obj=None):
        return _is_administrator(request.user)


class ReportEditInline(admin.TabularInline):
    """The sender's edits (FR-66): read-only history."""

    model = ReportEdit
    extra = 0
    can_delete = False
    fields = ["edited_at", "edited_by", "changes"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


class ContentFlagInline(admin.TabularInline):
    """Code of Conduct flags (FR-106/107)."""

    model = ContentFlag
    fk_name = "report"
    extra = 0
    can_delete = False
    fields = ["flagged_at", "flagged_by", "reason", "note", "outcome", "decided_at", "decided_by"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(SpotterReport)
class SpotterReportAdmin(admin.ModelAdmin):
    inlines = [ObservationInline, CasualtyInline, ReportEditInline, ContentFlagInline]
    list_display = [
        "observed_at",
        "category",
        "hazard",
        "magnitude",
        "source",
        "reporter_callsign",
        "reporter_trained",
        "submitted_by",
        "location_text",
        "moderation_status",
        "is_test",
    ]
    list_filter = [
        "category",
        "source",
        "is_test",
        "reporter_trained",
        "hazard",
        "geocode_status",
        "moderation_status",
    ]
    search_fields = ["reporter_callsign", "reporter_name", "location_text", "notes"]
    date_hierarchy = "observed_at"
    list_select_related = ["hazard", "submitted_by"]
    readonly_fields = [
        "public_id",
        "client_submission_id",
        "submitted_by",
        "reporter_trained",
        "is_test",
        "test_of",
        "observed_tz",
        "geocode_status",
        "acknowledged_at",
        "created_at",
        "created_by",
        "modified_at",
        "modified_by",
    ]

    def has_delete_permission(self, request, obj=None):
        """FR-118: only administrators delete reports; moderators and submitters can't."""
        return _is_administrator(request.user) and super().has_delete_permission(request, obj)

    def save_model(self, request, obj, form, change):
        obj.modified_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(HazardType)
class HazardTypeAdmin(admin.ModelAdmin):
    list_display = ["label", "code", "magnitude_label", "magnitude_unit", "sort_order", "is_active"]
    list_editable = ["sort_order", "is_active"]
