from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from apps.accounts.views import admin_login
from apps.core import setup_views, views
from apps.core.csp_report import csp_report

admin.site.site_header = "Storm Spotter Suite — Admin"
admin.site.site_title = "Storm Spotter Suite Admin"
# The admin is a separate service/host (FR-111), so "View site" must point at the public
# app's URL; the admin's own "/" is just the admin index.
admin.site.site_url = settings.PUBLIC_BASE_URL + "/"
# Sign in through the same page/options as the public site (separate session cookie).
admin.site.login = admin_login

urlpatterns = [
    # Before the admin include: the admin's catch-all would otherwise swallow it.
    path("healthz", views.healthz, name="healthz"),
    # First-time setup (apps.core.setup_views): before the admin's catch-all too.
    path("setup/", setup_views.start, name="setup"),
    path("setup/code/", setup_views.code, name="setup-code"),
    path("setup/confirm/", setup_views.reauth, name="setup-reauth"),
    path("setup/<str:step>/", setup_views.step, name="setup-step"),
    path("csp-report/", csp_report, name="csp-report"),
    path("favicon.ico", views.favicon),
    path("config/", include("apps.console.urls")),
    path("", include("apps.accounts.urls")),
    path("", admin.site.urls),
]
