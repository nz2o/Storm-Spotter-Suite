from django.contrib import admin
from django.urls import path

from apps.core import views

admin.site.site_header = "Storm Spotter Suite — Admin"
admin.site.site_title = "Storm Spotter Suite Admin"

urlpatterns = [
    # Before the admin include: the admin's catch-all would otherwise swallow it.
    path("healthz", views.healthz, name="healthz"),
    path("", admin.site.urls),
]
