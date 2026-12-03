from django import forms
from django.contrib import admin, messages

from .models import Place, RetentionPolicy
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


class PlaceForm(forms.ModelForm):
    """Latitude/longitude boxes, not a map widget (no third-party map scripts in the admin)."""

    latitude = forms.FloatField(min_value=-90, max_value=90)
    longitude = forms.FloatField(min_value=-180, max_value=180)

    class Meta:
        model = Place
        fields = ["text", "source", "provider"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.location is not None:
            self.fields["latitude"].initial = round(self.instance.location.y, 6)
            self.fields["longitude"].initial = round(self.instance.location.x, 6)

    def save(self, commit=True):
        from django.contrib.gis.geos import Point

        from .models import normalize_place

        obj = super().save(commit=False)
        obj.key = normalize_place(obj.text)
        obj.location = Point(
            self.cleaned_data["longitude"], self.cleaned_data["latitude"], srid=4326
        )
        if commit:
            obj.save()
        return obj


@admin.register(Place)
class PlaceAdmin(admin.ModelAdmin):
    """Remembered places: fix or delete a wrong one (it's looked up again next time)."""

    form = PlaceForm
    list_display = ("text", "source", "provider", "uses", "updated_at")
    list_filter = ("source", "provider")
    search_fields = ("text", "key")
    readonly_fields = ("key", "created_at", "updated_at", "uses")
