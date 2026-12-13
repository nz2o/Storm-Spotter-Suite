from django.urls import path

from . import views

urlpatterns = [
    path("stats/", views.index, name="stats"),
    path("stats/activity/", views.activity_page, name="stats-activity"),
    path("stats/activity.csv", views.activity_csv, name="stats-activity-csv"),
    path("stats/nets/", views.nets_page, name="stats-nets"),
    path("stats/nets.csv", views.nets_csv, name="stats-nets-csv"),
]
