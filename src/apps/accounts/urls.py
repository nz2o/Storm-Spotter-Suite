"""Account pages. Ours come before allauth's include so their paths win."""

from django.urls import include, path, re_path

from . import views

urlpatterns = [
    path("accounts/profile/", views.profile, name="account_profile"),
    path("accounts/places/", views.places_save, name="account_places"),
    path("accounts/places/lookup/", views.places_lookup, name="account_places_lookup"),
    path("accounts/prefs/", views.prefs_save, name="account_prefs"),
    path("accounts/prefs/manage/", views.prefs_manage, name="account_prefs_manage"),
    path("accounts/agree/", views.agree, name="account_agree"),
    path("accounts/pending/", views.pending, name="account_pending"),
    # Guards allauth's own provider login views (same URLs, so reverse() is unchanged).
    re_path(
        r"^accounts/(?P<provider>slack|google|microsoft)/login/$",
        views.provider_login,
        name="provider_login_guard",
    ),
    path("accounts/", include("allauth.urls")),
    path("policies/<slug:slug>/", views.policy, name="policy"),
]
