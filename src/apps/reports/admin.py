from django.contrib import admin

from .models import HazardType, SpotterReport


def _is_administrator(user):
    return user.is_superuser or user.groups.filter(name="administrator").exists()


@admin.register(SpotterReport)
class SpotterReportAdmin(admin.ModelAdmin):
    list_display = [
        "observed_at",
        "hazard",
        "magnitude",
        "reporter_callsign",
        "reporter_trained",
        "submitted_by",
        "location_text",
        "moderation_status",
        "is_test",
    ]
    list_filter = ["is_test", "reporter_trained", "hazard", "moderation_status"]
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
