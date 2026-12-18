from django.urls import path

from . import views

urlpatterns = [
    path("stats/", views.index, name="stats"),
    path("stats/activity/", views.activity_page, name="stats-activity"),
    path("stats/activity.csv", views.activity_csv, name="stats-activity-csv"),
    path("stats/nets/", views.nets_page, name="stats-nets"),
    path("stats/nets.csv", views.nets_csv, name="stats-nets-csv"),
    path("stats/relay/", views.relay_page, name="stats-relay"),
    path("stats/relay.csv", views.relay_csv, name="stats-relay-csv"),
    path("stats/moderation/", views.moderation_page, name="stats-moderation"),
    path("stats/moderation.csv", views.moderation_csv, name="stats-moderation-csv"),
    path("stats/training/", views.training_page, name="stats-training"),
    path("stats/training.csv", views.training_csv, name="stats-training-csv"),
    path("stats/licences/", views.licences_page, name="stats-licences"),
    path("stats/licences.csv", views.licences_csv, name="stats-licences-csv"),
    path("stats/training/settings/", views.training_settings, name="stats-training-settings"),
]
