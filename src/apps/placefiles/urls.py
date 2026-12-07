from django.urls import path

from . import views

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
    path("accounts/placefiles/", views.mine_upload, name="account_placefiles"),
    path("accounts/placefiles/<int:pk>/", views.mine_change, name="account_placefile"),
]
