from django.urls import path

from . import callsign_views, schedule_views, views

urlpatterns = [
    path("net/", views.index, name="nets"),
    path("districts/", views.districts_page, name="districts"),
    path("map/districts/<int:org_id>.geojson", views.map_districts, name="map-districts"),
    path("net/start/", views.start, name="net-start"),
    path("net/join/", views.join, name="net-join"),
    path("net/status/", views.net_status, name="net-status"),
    path("net/home-panel/", views.home_panel, name="net-home-panel"),
    path("net/schedules/", schedule_views.page, name="net-schedules"),
    path("net/schedules/new/", schedule_views.edit, name="net-schedule-new"),
    path("net/schedules/<int:pk>/", schedule_views.edit, name="net-schedule-edit"),
    path("net/schedules/<int:pk>/cancel/", schedule_views.cancel, name="net-schedule-cancel"),
    path("net/schedules/<int:pk>/delete/", schedule_views.delete, name="net-schedule-delete"),
    path("net/callsigns/", callsign_views.page, name="net-callsigns"),
    path("net/callsigns/add/", callsign_views.add, name="net-callsign-add"),
    path("net/callsigns/<int:pk>/", callsign_views.change, name="net-callsign-change"),
    path("net/<int:pk>/", views.net_page, name="net"),
    path("net/<int:pk>/check-in/", views.check_in_link, name="net-check-in"),
    path("net/<int:pk>/report/", views.after_action, name="net-report"),
    path("net/<int:pk>/report.<str:fmt>", views.after_action, name="net-report-file"),
    path("net/<int:pk>/poll/", views.poll, name="net-poll"),
    path("net/<int:pk>/map/", views.net_map, name="net-map"),
    path("net/<int:pk>/log/recent/", views.log_recent, name="net-log-recent"),
    path("net/<int:pk>/en-route/", views.en_route, name="net-en-route"),
    path("net/<int:pk>/act/<str:name>/", views.act, name="net-act"),
]
