from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from apps.core import views

admin.site.site_header = "Storm Spotter Suite — Admin"
admin.site.site_title = "Storm Spotter Suite Admin"
# The admin is a separate service/host (FR-111), so "View site" must point at the public
# app's URL; the admin's own "/" is just the admin index.
admin.site.site_url = settings.PUBLIC_BASE_URL + "/"

urlpatterns = [
    # Before the admin include: the admin's catch-all would otherwise swallow it.
    path("healthz", views.healthz, name="healthz"),
    path("config/", include("apps.console.urls")),
    path("", admin.site.urls),
]
