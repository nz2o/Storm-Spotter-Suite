"""APRS monitor service (spotter.settings.aprs): its read-only API, nothing else."""

from django.urls import path

from apps.aprsmon import views

urlpatterns = [
    path("healthz", views.healthz),
    path("v1/config", views.config),
    path("v1/status", views.status),
    path("v1/stations", views.stations),
    path("v1/station/<str:callsign>", views.station),
    path("v1/followed", views.followed),
    path("v1/voice", views.voice),
    path("v1/messages", views.messages),
    path("v1/emergencies", views.emergencies),
    path("v1/weather", views.weather),
    path("v1/power", views.power_signs),
    path("v1/census", views.census),
    path("v1/recent", views.recent),
]
