"""Account pages. Ours come before allauth's include so their paths win."""

from functools import wraps

from django.conf import settings
from django.shortcuts import redirect
from django.urls import include, path, re_path

from . import distress_views, onboarding, views


def _public_page(view):
    """These pages link to the map and other public-only pages, so on the admin service
    (its own URLconf, which mounts these account URLs for sign-in) they'd fail to render.
    There they send you to the same page on the public site instead."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if settings.SERVICE_ROLE == "admin":
            return redirect(settings.PUBLIC_BASE_URL + request.get_full_path())
        return view(request, *args, **kwargs)

    return wrapper


urlpatterns = [
    path(
        "accounts/profile/setup/<slug:replay_step>/",
        _public_page(onboarding.wizard),
        name="account_replay",
    ),
    path("accounts/welcome/", _public_page(onboarding.wizard), name="account_onboarding"),
    path("accounts/profile/", _public_page(views.profile), name="account_profile"),
    path("accounts/places/", views.places_save, name="account_places"),
    path("places/home-work/", _public_page(views.places_home), name="places-home"),
    path("places/tracking/", _public_page(views.places_tracking), name="places-tracking"),
    path("accounts/photo/", views.photo_save, name="account_photo"),
    path("accounts/places/lookup/", views.places_lookup, name="account_places_lookup"),
    path("accounts/prefs/", views.prefs_save, name="account_prefs"),
    path("accounts/presence/", views.presence_save, name="account_presence"),
    path("accounts/prefs/manage/", views.prefs_manage, name="account_prefs_manage"),
    path("accounts/agree/", views.agree, name="account_agree"),
    path("accounts/my-data/", views.export_data, name="account_export"),
    path("accounts/deactivate/", views.deactivate, name="account_deactivate"),
    path("people/", views.people, name="people"),
    path("people/<int:pk>/", views.person, name="person"),
    path("people/<int:pk>/photo/", views.photo_file, name="person-photo"),
    path("people/<int:pk>/edit/", views.person_edit, name="person-edit"),
    path("people/<int:pk>/edit/photo/", views.person_photo_edit, name="person-photo-edit"),
    path("people/<int:pk>/suspend/", views.person_suspend, name="person-suspend"),
    path("people/<int:pk>/trail/", views.person_trail, name="person-trail"),
    path("accounts/tracking/", views.tracking_settings, name="account_tracking"),
    path("distress/raise/", distress_views.raise_call, name="distress-raise"),
    path("distress/update/", distress_views.update, name="distress-update"),
    path("distress/cancel/", distress_views.cancel, name="distress-cancel"),
    path("map/distress/", distress_views.map_distress, name="map-distress"),
    path("people/<int:pk>/lift/", views.person_lift, name="person-lift"),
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
