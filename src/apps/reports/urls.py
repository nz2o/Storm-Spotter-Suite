from django.urls import path

from . import views

urlpatterns = [
    path("report/", views.report_page, name="report"),
    path("report/submit/", views.submit, name="report-submit"),
    path("report/sw.js", views.service_worker, name="report-sw"),
    path("reports/recent/", views.recent, name="reports-recent"),
    path("reports/mine/", views.mine, name="reports-mine"),
    path("reports/<uuid:public_id>/", views.detail, name="report-detail"),
    path("reports/<uuid:public_id>/edit/", views.edit_page, name="report-edit"),
    path("reports/<uuid:public_id>/edit/save/", views.edit_save, name="report-edit-save"),
    path("reports/<uuid:public_id>/flag/", views.flag_report, name="report-flag"),
    path("moderation/", views.moderation_page, name="moderation"),
    path(
        "moderation/<uuid:public_id>/<str:action>/",
        views.moderate,
        name="moderate",
    ),
    path("reports/log/", views.report_log, name="report-log"),
    path("reports/log.csv", views.report_log_export, {"fmt": "csv"}, name="report-log-csv"),
    path(
        "reports/log.geojson",
        views.report_log_export,
        {"fmt": "geojson"},
        name="report-log-geojson",
    ),
    path("reports/lsr/<int:pk>/", views.lsr_detail, name="lsr-detail"),
]
