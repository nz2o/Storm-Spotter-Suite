from django.contrib import admin, messages

from .models import RetentionPolicy
from .retention import run_retention


@admin.register(RetentionPolicy)
class RetentionPolicyAdmin(admin.ModelAdmin):
    list_display = (
        "__str__",
        "is_enabled",
        "archive_after_months",
        "archive_keep_months",
        "last_run_at",
        "last_result",
        "last_error",
    )
    fields = (
        "is_enabled",
        "archive_after_months",
        "archive_keep_months",
        "last_run_at",
        "last_result",
        "last_error",
    )
    readonly_fields = ("last_run_at", "last_result", "last_error")
    actions = ["run_now"]

    def has_add_permission(self, request):
        return False  # one row per partitioned table, seeded by migration

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        obj.modified_by = request.user
        super().save_model(request, obj, form, change)

    @admin.action(description="Run retention now for selected tables")
    def run_now(self, request, queryset):
        try:
            outcomes = run_retention(policies=list(queryset))
        except Exception as exc:
            self.message_user(request, f"Retention failed: {exc}", messages.ERROR)
            return
        labels = dict(RetentionPolicy.Table.choices)
        for table, result in outcomes.items():
            self.message_user(request, f"{labels[table]}: {result.summary()}", messages.SUCCESS)
