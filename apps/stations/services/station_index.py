"""In-memory spatial index of fuel stations for fast "which stations are along this route" queries.

All stations (~6.5k rows) are loaded once per process into numpy arrays, so a corridor query is a
few vectorised operations instead of thousands of database lookups.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields
from decimal import Decimal
from functools import lru_cache

import numpy as np

from apps.common.geo import haversine_miles
from apps.stations.models import FuelStation

MILES_PER_DEGREE_LAT = 69.0
_ROUTE_CHUNK_POINTS = 64


@dataclass(frozen=True, slots=True)
class StationRecord:
    id: int
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    retail_price: Decimal
    latitude: float
    longitude: float


@dataclass(frozen=True, slots=True)
class CorridorStation:
    station: StationRecord
    route_mile: float
    offset_miles: float


class StationIndex:
    def __init__(self, records: list[StationRecord]) -> None:
        self.records = records
        self._lat = np.array([r.latitude for r in records], dtype=float)
        self._lng = np.array([r.longitude for r in records], dtype=float)

    def __len__(self) -> int:
        return len(self.records)

    @classmethod
    def from_database(cls) -> StationIndex:
        names = [field.name for field in fields(StationRecord)]
        rows = FuelStation.objects.order_by("id").values_list(*names)
        return cls([StationRecord(*row) for row in rows])

    def stations_along_route(
        self, route_points: np.ndarray, route_miles: np.ndarray, corridor_miles: float
    ) -> list[CorridorStation]:
        """Stations within `corridor_miles` of the route, sorted by distance along the route.

        `route_points` should be densely sampled (lat, lng) rows, e.g. every ~1 mile, and
        `route_miles` the distance along the route of each point. The route is processed in
        chunks: a cheap bounding-box test discards most stations before exact distances are
        computed, which keeps memory flat and the query in the low milliseconds.
        """
        if not self.records or len(route_points) == 0:
            return []
        best_offset = np.full(len(self.records), np.inf)
        best_mile = np.zeros(len(self.records))
        lat_buffer = corridor_miles / MILES_PER_DEGREE_LAT

        for start in range(0, len(route_points), _ROUTE_CHUNK_POINTS):
            chunk = route_points[start : start + _ROUTE_CHUNK_POINTS + 1]
            chunk_miles = route_miles[start : start + _ROUTE_CHUNK_POINTS + 1]
            max_abs_lat = min(float(np.abs(chunk[:, 0]).max()) + lat_buffer, 89.0)
            lng_buffer = corridor_miles / (
                MILES_PER_DEGREE_LAT * math.cos(math.radians(max_abs_lat))
            )
            candidates = np.flatnonzero(
                (self._lat >= chunk[:, 0].min() - lat_buffer)
                & (self._lat <= chunk[:, 0].max() + lat_buffer)
                & (self._lng >= chunk[:, 1].min() - lng_buffer)
                & (self._lng <= chunk[:, 1].max() + lng_buffer)
            )
            if candidates.size == 0:
                continue
            distances = haversine_miles(
                self._lat[candidates, None], self._lng[candidates, None], chunk[:, 0], chunk[:, 1]
            )
            nearest = np.argmin(distances, axis=1)
            offsets = distances[np.arange(candidates.size), nearest]
            improved = offsets < best_offset[candidates]
            best_offset[candidates[improved]] = offsets[improved]
            best_mile[candidates[improved]] = chunk_miles[nearest[improved]]

        selected = np.flatnonzero(best_offset <= corridor_miles)
        selected = selected[np.argsort(best_mile[selected], kind="stable")]
        return [
            CorridorStation(
                station=self.records[i],
                route_mile=float(best_mile[i]),
                offset_miles=float(best_offset[i]),
            )
            for i in selected
        ]


@lru_cache(maxsize=1)
def get_station_index() -> StationIndex:
    """Process-wide index. Call `get_station_index.cache_clear()` after re-importing stations."""
    return StationIndex.from_database()
