"""Orchestrates a route plan: routing call (cached) -> stations along route -> cheapest stops."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Any

import numpy as np
from django.conf import settings
from django.core.cache import cache

from apps.common.geo import (
    METERS_PER_MILE,
    LatLng,
    cumulative_miles,
    resample_polyline,
    simplify_polyline,
)
from apps.routing.exceptions import RouteNotFoundError
from apps.routing.services.fuel_optimizer import FuelCandidate, StartTank, plan_fuel_stops
from apps.routing.services.location_resolver import ResolvedLocation
from apps.routing.services.ors_client import OpenRouteServiceClient, Route
from apps.stations.services.station_index import CorridorStation, StationRecord, get_station_index

logger = logging.getLogger(__name__)

ROUTE_CACHE_VERSION = 1
CORRIDOR_SAMPLE_STEP_MILES = 1.0
MAP_SIMPLIFY_TOLERANCE_DEG = 0.0005  # ~50 m; only affects the returned geometry, not the maths
CENTS = Decimal("0.01")
THOUSANDTHS = Decimal("0.001")


@dataclass(frozen=True, slots=True)
class FuelStop:
    station: StationRecord
    route_mile: float
    offset_miles: float
    gallons: Decimal
    cost: Decimal

    @property
    def price_per_gallon(self) -> Decimal:
        return self.station.retail_price


@dataclass(frozen=True)
class RoutePlan:
    start: ResolvedLocation
    finish: ResolvedLocation
    start_tank: StartTank
    distance_miles: float
    duration_hours: float
    fuel_stops: list[FuelStop]
    total_gallons: Decimal
    total_fuel_cost: Decimal
    geometry: list[list[float]]  # GeoJSON order: [lng, lat]
    stations_considered: int
    routing_api_calls: int
    cached: bool
    assumptions: dict[str, Any] = field(default_factory=dict)


def plan_route(
    start: ResolvedLocation,
    finish: ResolvedLocation,
    start_tank: StartTank = StartTank.EMPTY,
    client: OpenRouteServiceClient | None = None,
) -> RoutePlan:
    config = settings.FUEL_PLANNER
    route, cached = _get_route(start.point, finish.point, client)

    points = np.asarray(route.coordinates, dtype=float)
    road_miles = route.distance_meters / METERS_PER_MILE
    miles = cumulative_miles(points)
    if miles[-1] > 0 and road_miles > 0:
        # Align mile markers with the road distance reported by the routing engine.
        miles *= road_miles / miles[-1]
    distance_miles = float(miles[-1])

    dense_points, dense_miles = resample_polyline(points, miles, CORRIDOR_SAMPLE_STEP_MILES)
    corridor = get_station_index().stations_along_route(
        dense_points, dense_miles, config["CORRIDOR_MILES"]
    )

    purchases = plan_fuel_stops(
        [FuelCandidate(c, c.route_mile, float(c.station.retail_price)) for c in corridor],
        total_miles=distance_miles,
        max_range_miles=config["MAX_RANGE_MILES"],
        start_tank=start_tank,
        first_stop_max_miles=config["FIRST_STOP_MAX_MILES"],
    )
    stops = [_to_fuel_stop(p.candidate.ref, p.gallons(config["MPG"])) for p in purchases]

    return RoutePlan(
        start=start,
        finish=finish,
        start_tank=start_tank,
        distance_miles=round(distance_miles, 1),
        duration_hours=round(route.duration_seconds / 3600, 2),
        fuel_stops=stops,
        total_gallons=sum((s.gallons for s in stops), Decimal("0.000")),
        total_fuel_cost=sum((s.cost for s in stops), Decimal("0.00")),
        geometry=[
            [round(lng, 5), round(lat, 5)]
            for lat, lng in simplify_polyline(points, MAP_SIMPLIFY_TOLERANCE_DEG)
        ],
        stations_considered=len(corridor),
        routing_api_calls=0 if cached else 1,
        cached=cached,
        assumptions=build_assumptions(start_tank),
    )


def build_assumptions(start_tank: StartTank) -> dict[str, Any]:
    config = settings.FUEL_PLANNER
    return {
        "vehicle_max_range_miles": config["MAX_RANGE_MILES"],
        "vehicle_mpg": config["MPG"],
        "tank_capacity_gallons": round(config["MAX_RANGE_MILES"] / config["MPG"], 2),
        "start_tank": str(start_tank),
        "start_tank_note": (
            "Vehicle starts empty; fuel used to reach the first stop is billed at that stop's "
            "price, so the total covers the entire trip."
            if start_tank is StartTank.EMPTY
            else "Vehicle starts with a full tank; only fuel bought en route is counted."
        ),
        "station_corridor_miles": config["CORRIDOR_MILES"],
        "station_location_precision": "city centre (Census Gazetteer)",
        "detour_to_station_ignored": True,
        "fuel_needed_at_destination": False,
        "price_source": "Lowest listed retail price per OPIS station in the provided CSV",
    }


def _to_fuel_stop(corridor_station: CorridorStation, gallons: float) -> FuelStop:
    gallons_dec = Decimal(str(gallons)).quantize(THOUSANDTHS, rounding=ROUND_HALF_UP)
    cost = (gallons_dec * corridor_station.station.retail_price).quantize(
        CENTS, rounding=ROUND_HALF_UP
    )
    return FuelStop(
        station=corridor_station.station,
        route_mile=round(corridor_station.route_mile, 1),
        offset_miles=round(corridor_station.offset_miles, 1),
        gallons=gallons_dec,
        cost=cost,
    )


def _route_cache_key(start: LatLng, finish: LatLng) -> str:
    return (
        f"route:v{ROUTE_CACHE_VERSION}:{settings.OPENROUTESERVICE['PROFILE']}:"
        f"{start.lat:.5f},{start.lng:.5f}:{finish.lat:.5f},{finish.lng:.5f}"
    )


def _get_route(
    start: LatLng, finish: LatLng, client: OpenRouteServiceClient | None
) -> tuple[Route, bool]:
    key = _route_cache_key(start, finish)
    route = cache.get(key)
    if route is not None:
        return route, True
    route = (client or get_ors_client()).directions(start, finish)
    if len(route.coordinates) < 2:
        raise RouteNotFoundError()
    cache.set(key, route, settings.FUEL_PLANNER["ROUTE_CACHE_TTL_SECONDS"])
    logger.info(
        "Route fetched from ORS: %.0f m, %d points", route.distance_meters, len(route.coordinates)
    )
    return route, False


@lru_cache(maxsize=1)
def get_ors_client() -> OpenRouteServiceClient:
    """Shared client so the HTTP connection pool (keep-alive) is reused across requests."""
    return OpenRouteServiceClient.from_settings()
