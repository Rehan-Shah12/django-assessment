from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from urllib.parse import urlencode

from django.urls import reverse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.routing.exceptions import LocationNotFoundError
from apps.routing.services.fuel_optimizer import StartTank
from apps.routing.services.location_resolver import ResolvedLocation, resolve_location
from apps.routing.services.route_planner import RoutePlan

LOCATION_HELP = "US location as 'City, ST' (e.g. 'Chicago, IL') or 'lat,lng' (e.g. '41.88,-87.63')."
_PRICE_PLACES = Decimal("0.001")


# --- Input ---------------------------------------------------------------------------------


class RoutePlanQuerySerializer(serializers.Serializer):
    start = serializers.CharField(max_length=120, help_text=LOCATION_HELP)
    finish = serializers.CharField(max_length=120, help_text=LOCATION_HELP)
    start_tank = serializers.ChoiceField(
        choices=[t.value for t in StartTank],
        default=StartTank.EMPTY.value,
        help_text="'empty' (default): the cost covers the whole trip. 'full': leave with a full "
        "tank and count only fuel bought on the way.",
    )

    @staticmethod
    def _resolve(value: str) -> ResolvedLocation:
        try:
            return resolve_location(value)
        except LocationNotFoundError as exc:
            raise serializers.ValidationError(exc.message) from exc

    def validate_start(self, value: str) -> ResolvedLocation:
        return self._resolve(value)

    def validate_finish(self, value: str) -> ResolvedLocation:
        return self._resolve(value)

    def validate_start_tank(self, value: str) -> StartTank:
        return StartTank(value)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["start"].point == attrs["finish"].point:
            raise serializers.ValidationError({"finish": "Start and finish must be different."})
        return attrs


# --- Output --------------------------------------------------------------------------------


class LocationSerializer(serializers.Serializer):
    query = serializers.CharField()
    label = serializers.CharField()
    lat = serializers.FloatField(source="point.lat")
    lng = serializers.FloatField(source="point.lng")


class FuelStopSerializer(serializers.Serializer):
    opis_id = serializers.IntegerField(source="station.opis_id")
    name = serializers.CharField(source="station.name")
    address = serializers.CharField(source="station.address")
    city = serializers.CharField(source="station.city")
    state = serializers.CharField(source="station.state")
    lat = serializers.FloatField(source="station.latitude")
    lng = serializers.FloatField(source="station.longitude")
    route_mile = serializers.FloatField()
    distance_from_route_miles = serializers.FloatField(source="offset_miles")
    price_per_gallon = serializers.DecimalField(
        max_digits=8, decimal_places=3, rounding=ROUND_HALF_UP
    )
    gallons = serializers.DecimalField(max_digits=8, decimal_places=3, rounding=ROUND_HALF_UP)
    cost = serializers.DecimalField(max_digits=10, decimal_places=2, rounding=ROUND_HALF_UP)


class RoutePlanSerializer(serializers.Serializer):
    start = LocationSerializer()
    finish = LocationSerializer()
    distance_miles = serializers.FloatField()
    duration_hours = serializers.FloatField()
    fuel_stops = FuelStopSerializer(many=True)
    number_of_stops = serializers.SerializerMethodField()
    total_gallons = serializers.DecimalField(max_digits=10, decimal_places=3)
    total_fuel_cost = serializers.DecimalField(max_digits=12, decimal_places=2)
    map = serializers.SerializerMethodField(help_text="GeoJSON FeatureCollection")
    map_url = serializers.SerializerMethodField(help_text="Interactive HTML map of this plan")
    assumptions = serializers.DictField()
    meta = serializers.SerializerMethodField()

    def get_number_of_stops(self, plan: RoutePlan) -> int:
        return len(plan.fuel_stops)

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_map(self, plan: RoutePlan) -> dict[str, Any]:
        return build_feature_collection(plan)

    def get_map_url(self, plan: RoutePlan) -> str:
        request = self.context["request"]
        query = urlencode(
            {"start": plan.start.query, "finish": plan.finish.query, "start_tank": plan.start_tank}
        )
        return request.build_absolute_uri(f"{reverse('routing:route-plan-map')}?{query}")

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_meta(self, plan: RoutePlan) -> dict[str, Any]:
        return {
            "routing_api_calls": plan.routing_api_calls,
            "route_cached": plan.cached,
            "stations_considered": plan.stations_considered,
        }


def build_feature_collection(plan: RoutePlan) -> dict[str, Any]:
    def point(lat: float, lng: float, properties: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
            "properties": properties,
        }

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": plan.geometry},
            "properties": {
                "kind": "route",
                "distance_miles": plan.distance_miles,
                "duration_hours": plan.duration_hours,
            },
        },
        point(
            plan.start.point.lat, plan.start.point.lng, {"kind": "start", "label": plan.start.label}
        ),
        point(
            plan.finish.point.lat,
            plan.finish.point.lng,
            {"kind": "finish", "label": plan.finish.label},
        ),
    ]
    for order, stop in enumerate(plan.fuel_stops, start=1):
        features.append(
            point(
                stop.station.latitude,
                stop.station.longitude,
                {
                    "kind": "fuel_stop",
                    "order": order,
                    "name": stop.station.name,
                    "city": stop.station.city,
                    "state": stop.station.state,
                    "route_mile": stop.route_mile,
                    "price_per_gallon": str(
                        stop.price_per_gallon.quantize(_PRICE_PLACES, rounding=ROUND_HALF_UP)
                    ),
                    "gallons": str(stop.gallons),
                    "cost": str(stop.cost),
                },
            )
        )
    return {"type": "FeatureCollection", "features": features}
