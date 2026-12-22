from django.urls import path

from . import user_views, views

urlpatterns = [
    path("api/v1/", views.index, name="api-index"),
    path("api/v1/reports", views.reports, name="api-reports"),
    path("api/v1/reports.<str:fmt>", views.reports, name="api-reports-file"),
    path("api/v1/reports/<uuid:public_id>", views.report, name="api-report"),
    path("api/v1/nets", views.nets, name="api-nets"),
    path("api/v1/nets/<int:pk>", views.net, name="api-net"),
    path("api/v1/nets/<int:pk>/roster.csv", views.net_roster_csv, name="api-net-roster"),
    path("api/v1/nets/<int:pk>/log.csv", views.net_log_csv, name="api-net-log"),
    path("api/", user_views.docs, name="api-docs"),
    path("accounts/api-keys/", user_views.page, name="api-keys"),
    path("accounts/api-keys/new/", user_views.create, name="api-key-create"),
    path("accounts/api-keys/<int:pk>/revoke/", user_views.revoke, name="api-key-revoke"),
]
