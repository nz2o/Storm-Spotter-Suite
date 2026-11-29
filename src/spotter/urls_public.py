from django.urls import path

from apps.core import views

urlpatterns = [
    path("", views.home, name="home"),
    path("healthz", views.healthz, name="healthz"),
    path("relay-maps/<str:name>", views.relay_map, name="relay-map"),
]
