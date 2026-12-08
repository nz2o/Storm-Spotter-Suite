from django.urls import path

from apps.placefiles import console as placefile_console

from . import views

app_name = "console"

urlpatterns = [
    path("", views.index, name="index"),
    path("status/", views.status_page, name="status"),
    path("alerts/refire/", views.alerts_refire, name="alerts-refire"),
    path("spc/refire/", views.spc_refire, name="spc-refire"),
    path("refire-everything/", views.refire_everything, name="refire-everything"),
    path("slack/", views.slack_page, name="slack"),
    path("slack/verify/", views.slack_verify, name="slack-verify"),
    path("slack/manifest.json", views.slack_manifest, name="slack-manifest"),
    path("streams/", views.streams_page, name="streams"),
    path("streams/post-all-active/", views.post_all_active, name="post-all-active"),
    path("streams/<str:code>/", views.stream_save, name="stream-save"),
    path("streams/<str:code>/test/", views.stream_test, name="stream-test"),
    path("event-types/", views.event_types_page, name="event-types"),
    path("event-types/<int:pk>/", views.event_type_save, name="event-type-save"),
    path(
        "event-types/<int:pk>/reset-color/", views.event_type_reset_color, name="event-type-reset"
    ),
    path("test-messages/", views.test_messages_page, name="test-messages"),
    path("test-messages/send/", views.test_messages_send, name="test-messages-send"),
    path("polling/", views.polling_page, name="polling"),
    path("nwws/", views.nwws_page, name="nwws"),
    path("polling/<str:key>/", views.polling_save, name="polling-save"),
    path("accounts/", views.accounts_page, name="accounts"),
    path("reports/", views.reports_page, name="reports"),
    path("photos/", views.photos_page, name="photos"),
    path("photos/check/", views.photos_check, name="photos-check"),
    path("nets/", views.nets_page, name="nets"),
    path("map/", views.map_page, name="map"),
    path("map-layers/", views.map_layers_page, name="map-layers"),
    path("placefiles/", placefile_console.placefiles_page, name="placefiles"),
    path("placefiles/add/", placefile_console.placefile_add, name="placefile-add"),
    path("placefiles/settings/", placefile_console.placefile_settings, name="placefile-settings"),
    path("placefiles/<int:pk>/", placefile_console.placefile_change, name="placefile-change"),
    path("nets/role/", views.nets_role_add, name="nets-role-add"),
    path("accounts/add/", views.account_add, name="account-add"),
    path("accounts/settings/", views.account_settings, name="account-settings"),
    path("accounts/notify-test/", views.account_notify_test, name="account-notify-test"),
    path("accounts/<int:pk>/approve/", views.account_approve, name="account-approve"),
    path("accounts/<int:pk>/reject/", views.account_reject, name="account-reject"),
    path("accounts/<int:pk>/trained/", views.account_trained, name="account-trained"),
    path("accounts/<int:pk>/reactivate/", views.account_reactivate, name="account-reactivate"),
    path("accounts/suspension/<int:pk>/lift/", views.account_lift, name="account-lift"),
    path("accounts/<int:pk>/net-control/", views.account_net_control, name="account-net-control"),
    path("accounts/<int:pk>/role/", views.account_site_role, name="account-role"),
    path(
        "accounts/public-safety-auto/",
        views.account_public_safety_auto,
        name="account-public-safety-auto",
    ),
    path(
        "accounts/<int:pk>/public-safety/",
        views.account_public_safety,
        name="account-public-safety",
    ),
    path("signin/", views.signin_page, name="signin"),
    path("signin/password/", views.signin_password_save, name="signin-password"),
    path("signin/workspaces/", views.signin_workspace_add, name="signin-workspace-add"),
    path(
        "signin/workspaces/<str:team_id>/remove/",
        views.signin_workspace_remove,
        name="signin-workspace-remove",
    ),
    path("signin/<str:provider_id>/", views.signin_provider_save, name="signin-provider"),
    path("cwas/", views.cwas_page, name="cwas"),
    path("cwas/add/", views.cwa_add, name="cwa-add"),
    path("cwas/map-reach/", views.cwa_reach, name="cwa-reach"),
    path("cwas/<str:code>/toggle/", views.cwa_toggle, name="cwa-toggle"),
    path("cwas/<str:code>/primary/", views.cwa_primary, name="cwa-primary"),
    path("cwas/<str:code>/remove/", views.cwa_remove, name="cwa-remove"),
]
