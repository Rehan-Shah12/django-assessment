from django.urls import path

from .views import RoutePlanMapView, RoutePlanView

app_name = "routing"

urlpatterns = [
    path("route-plan/", RoutePlanView.as_view(), name="route-plan"),
    path("route-plan/map/", RoutePlanMapView.as_view(), name="route-plan-map"),
]
