from django.urls import path

from . import list_views, views

urlpatterns = [
    path("map/placefiles/", views.placefile_list, name="placefile-list"),
    path("map/placefiles/<int:pk>.json", views.placefile_data, name="placefile-data"),
    path(
        "map/placefiles/<int:pk>/icon/<int:file_number>/<int:icon_number>.png",
        views.placefile_icon,
        name="placefile-icon",
    ),
    path(
        "map/placefiles/<int:pk>/image/<int:index>.png",
        views.placefile_image,
        name="placefile-image",
    ),
    path("gr/icons/<slug:topic>.png", views.gr_feed_icons, name="gr-feed-icons"),
    path("gr/<slug:topic>.txt", views.gr_feed, name="gr-feed"),
    path("gr/<str:key>/<slug:topic>.txt", views.gr_feed, name="gr-feed-key"),
    path("gr/<str:key>/icons/places.png", views.gr_feed_place_icons, name="gr-feed-place-icons"),
    path("accounts/placefiles/links/", views.feed_key, name="account_placefile_links"),
    path("accounts/placefiles/", views.mine_upload, name="account_placefiles"),
    path("accounts/placefiles/<int:pk>/", views.mine_change, name="account_placefile"),
    # Place lists (FR-90/91, FR-181/182)
    path("places/", list_views.index, name="place-lists"),
    path("places/icons/", list_views.icons, name="place-icons"),
    path("places/placefiles/", views.places_placefiles, name="places-placefiles"),
    path("places/gr/", views.places_gr, name="places-gr"),
    path("places/<int:pk>/", list_views.edit, name="place-list"),
    path("places/<int:pk>/items/", list_views.items, name="place-list-items"),
    path("places/<int:pk>/items/<int:item_id>/", list_views.item, name="place-list-item"),
    path("places/<int:pk>/export.geojson", list_views.export, name="place-list-export"),
    path("map/place-lists/<int:pk>.geojson", list_views.data, name="place-list-data"),
    path("map/place-icons/<int:pk>.png", list_views.icon_png, name="place-icon"),
]
