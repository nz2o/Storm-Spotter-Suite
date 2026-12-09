from django.urls import path

from . import callsign_views, views

urlpatterns = [
    path("net/", views.index, name="nets"),
    path("net/start/", views.start, name="net-start"),
    path("net/callsigns/", callsign_views.page, name="net-callsigns"),
    path("net/callsigns/add/", callsign_views.add, name="net-callsign-add"),
    path("net/callsigns/<int:pk>/", callsign_views.change, name="net-callsign-change"),
    path("net/<int:pk>/", views.net_page, name="net"),
    path("net/<int:pk>/poll/", views.poll, name="net-poll"),
    path("net/<int:pk>/map/", views.net_map, name="net-map"),
    path("net/<int:pk>/log/recent/", views.log_recent, name="net-log-recent"),
    path("net/<int:pk>/en-route/", views.en_route, name="net-en-route"),
    path("net/<int:pk>/act/<str:name>/", views.act, name="net-act"),
]
