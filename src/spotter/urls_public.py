from django.urls import include, path

from apps.aprs import views as aprs_views
from apps.core import views
from apps.core.csp_report import csp_report
from apps.uls import views as uls_views
from apps.whereabouts import views as whereabouts_views

urlpatterns = [
    path("", views.home, name="home"),
    path("map/data/", views.map_data, name="map-data"),
    path("map/radar/", views.map_radar, name="map-radar"),
    path("map/spc/", views.map_spc, name="map-spc"),
    path("map/outlooks/", views.map_outlooks, name="map-outlooks"),
    path("map/obs/", views.map_obs, name="map-obs"),
    path("map/gauges/", views.map_gauges, name="map-gauges"),
    path("map/nwr/", views.map_nwr, name="map-nwr"),
    path("map/aprs/", aprs_views.map_aprs, name="map-aprs"),
    path("map/aprs/<str:callsign>/", aprs_views.map_aprs_station, name="map-aprs-station"),
    path("map/aprs-weather/", aprs_views.map_aprs_weather, name="map-aprs-weather"),
    path("map/aprs-power/", aprs_views.map_aprs_power, name="map-aprs-power"),
    path(
        "map/aprs-weather/<str:callsign>/",
        aprs_views.map_aprs_weather_history,
        name="map-aprs-weather-history",
    ),
    path("map/operators/", uls_views.map_operators, name="map-operators"),
    path("map/callsigns/", uls_views.callsign_checks, name="map-callsign-checks"),
    path("map/people/", whereabouts_views.map_people, name="map-people"),
    path("aprs/messages/", aprs_views.messages_page, name="aprs-messages"),
    path("aprs/messages/recent/", aprs_views.messages_recent, name="aprs-messages-recent"),
    path("gauges/<str:lid>/", views.gauge_detail, name="gauge-detail"),
    path("outlooks/", views.outlooks_panel, name="outlooks-panel"),
    path("outlooks/<int:pk>/", views.outlook_detail, name="outlook-detail"),
    path("outlooks/office/<str:code>/", views.outlook_office, name="outlook-office"),
    path("map/radar/sites/", views.map_radar_sites, name="map-radar-sites"),
    path("map/playback/", views.map_playback, name="map-playback"),
    path("map/playback/l2/", views.map_playback_l2, name="map-playback-l2"),
    path("map/radar/image/<str:key>.png", views.map_radar_image, name="map-radar-image"),
    path(
        "map/radar/l2/<str:site>/<str:stamp>/<str:moment>/<int:z>/<int:x>/<int:y>.png",
        views.map_radar_l2_tile,
        name="map-radar-l2-tile",
    ),
    path("alerts/active/", views.alerts_panel, name="alerts-active"),
    path("alerts/mine/", views.my_alerts, name="alerts-mine"),
    path("alerts/notices/", views.my_notices, name="alerts-notices"),
    path("alerts/<int:pk>/", views.alert_detail, name="alert-detail"),
    path("healthz", views.healthz, name="healthz"),
    path("csp-report/", csp_report, name="csp-report"),
    path("favicon.ico", views.favicon),
    path("relay-maps/<str:name>", views.relay_map, name="relay-map"),
    path("", include("apps.placefiles.urls")),
    path("", include("apps.accounts.urls")),
    path("", include("apps.reports.urls")),
    path("", include("apps.nets.urls")),
    path("", include("apps.stats.urls")),
    path("", include("apps.api.urls")),
]
