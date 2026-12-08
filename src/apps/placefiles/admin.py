from django.contrib import admin

from .models import Placefile


@admin.register(Placefile)
class PlacefileAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "kind", "is_enabled", "on_slack", "fetched_at")
    list_filter = ("kind", "is_enabled", "on_slack")
    search_fields = ("name", "url")
    readonly_fields = ("parsed", "fetched_at", "attempted_at", "fetch_error")
