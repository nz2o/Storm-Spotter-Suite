from django.urls import include, path

from apps.core import views

urlpatterns = [
    path("", views.home, name="home"),
    path("map/data/", views.map_data, name="map-data"),
    path("map/radar/", views.map_radar, name="map-radar"),
    path("map/spc/", views.map_spc, name="map-spc"),
    path("map/radar/sites/", views.map_radar_sites, name="map-radar-sites"),
    path("map/radar/image/<str:key>.png", views.map_radar_image, name="map-radar-image"),
    path(
        "map/radar/l2/<str:site>/<str:stamp>/<str:moment>/<int:z>/<int:x>/<int:y>.png",
        views.map_radar_l2_tile,
        name="map-radar-l2-tile",
    ),
    path("alerts/active/", views.alerts_panel, name="alerts-active"),
    path("alerts/<int:pk>/", views.alert_detail, name="alert-detail"),
    path("healthz", views.healthz, name="healthz"),
    path("relay-maps/<str:name>", views.relay_map, name="relay-map"),
    path("", include("apps.placefiles.urls")),
    path("", include("apps.accounts.urls")),
    path("", include("apps.reports.urls")),
    path("", include("apps.nets.urls")),
]
