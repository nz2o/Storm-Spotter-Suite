from django.urls import include, path

from apps.core import views

urlpatterns = [
    path("", views.home, name="home"),
    path("map/data/", views.map_data, name="map-data"),
    path("alerts/active/", views.alerts_panel, name="alerts-active"),
    path("healthz", views.healthz, name="healthz"),
    path("relay-maps/<str:name>", views.relay_map, name="relay-map"),
    path("", include("apps.accounts.urls")),
    path("", include("apps.reports.urls")),
]
