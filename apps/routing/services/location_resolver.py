"""Turn user input ("Chicago, IL" or "41.8781,-87.6298") into coordinates without network calls."""

from __future__ import annotations

import re
from dataclasses import dataclass

from apps.common.geo import LatLng, is_within_us
from apps.routing.exceptions import LocationNotFoundError
from apps.stations.services.gazetteer import get_gazetteer

_COORDINATES = re.compile(
    r"^\s*(?P<lat>[-+]?\d{1,2}(?:\.\d+)?)\s*,\s*(?P<lng>[-+]?\d{1,3}(?:\.\d+)?)\s*$"
)
_CITY_STATE = re.compile(
    r"^\s*(?P<city>[^\W\d_][\w .'\-]*?)\s*,\s*(?P<state>[A-Za-z]{2})"
    r"(?:\s*,\s*(?:USA|US|United States))?\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ResolvedLocation:
    query: str
    label: str
    point: LatLng


def resolve_location(raw: str) -> ResolvedLocation:
    query = raw.strip()
    if match := _COORDINATES.match(query):
        point = LatLng(lat=float(match["lat"]), lng=float(match["lng"]))
        if not (-90 <= point.lat <= 90 and -180 <= point.lng <= 180):
            raise LocationNotFoundError("Coordinates are out of range.")
        if not is_within_us(point):
            raise LocationNotFoundError("Coordinates must be within the United States.")
        return ResolvedLocation(query=query, label=f"{point.lat:.5f},{point.lng:.5f}", point=point)

    if match := _CITY_STATE.match(query):
        place = get_gazetteer().lookup(match["city"], match["state"])
        if place is None:
            raise LocationNotFoundError(
                f"Could not find '{match['city'].strip()}, {match['state'].upper()}' in the US "
                "place list. Check the spelling or pass coordinates as 'lat,lng'."
            )
        return ResolvedLocation(
            query=query,
            label=f"{place.name}, {place.state}",
            point=LatLng(lat=place.latitude, lng=place.longitude),
        )

    raise LocationNotFoundError(
        "Use 'City, ST' (for example 'Chicago, IL') or 'lat,lng' (for example '41.88,-87.63')."
    )
