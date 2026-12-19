"""Thin, defensive client for the OpenRouteService (ORS) HTTP API.

* Connect/read timeouts on every call; limited retries on transient 502/503/504 only.
* Upstream failures are translated into domain exceptions; raw upstream payloads and the API
  key are never propagated to API clients or logs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from apps.common.geo import LatLng
from apps.routing.exceptions import (
    RouteNotFoundError,
    RoutingServiceError,
    RoutingServiceUnavailableError,
)

logger = logging.getLogger(__name__)

# ORS error codes meaning "no route possible for these inputs" (client-side problem, not outage).
# 2004: route distance limit exceeded, 2009: route not found, 2010: point not routable.
_ROUTE_NOT_FOUND_CODES = {2004, 2009, 2010}


@dataclass(frozen=True, slots=True)
class Route:
    coordinates: list[tuple[float, float]]  # (lat, lng)
    distance_meters: float
    duration_seconds: float


class OpenRouteServiceClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        geocode_base_url: str,
        profile: str = "driving-car",
        connect_timeout: float = 3.05,
        read_timeout: float = 20.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._geocode_base_url = geocode_base_url.rstrip("/")
        self._profile = profile
        self._timeout = (connect_timeout, read_timeout)
        self._session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.3,
            status_forcelist=(502, 503, 504),
            allowed_methods=frozenset({"GET", "POST"}),
            raise_on_status=False,
        )
        self._session.mount("https://", HTTPAdapter(max_retries=retry))
        self._session.headers.update(
            {
                "Authorization": api_key,
                "Accept": "application/json, application/geo+json",
                "User-Agent": "fuel-route-optimizer/1.0",
            }
        )

    @classmethod
    def from_settings(cls) -> OpenRouteServiceClient:
        config = settings.OPENROUTESERVICE
        return cls(
            api_key=config["API_KEY"],
            base_url=config["BASE_URL"],
            geocode_base_url=config["GEOCODE_BASE_URL"],
            profile=config["PROFILE"],
            connect_timeout=config["CONNECT_TIMEOUT_SECONDS"],
            read_timeout=config["READ_TIMEOUT_SECONDS"],
        )

    def directions(self, start: LatLng, finish: LatLng) -> Route:
        """One routing call: driving directions with full geometry, no turn-by-turn text."""
        payload = {
            "coordinates": [[start.lng, start.lat], [finish.lng, finish.lat]],
            "instructions": False,
            "units": "m",
        }
        data = self._request("POST", f"/v2/directions/{self._profile}/geojson", json=payload)
        try:
            feature = data["features"][0]
            summary = feature["properties"]["summary"]
            coordinates = [(lat, lng) for lng, lat, *_ in feature["geometry"]["coordinates"]]
            return Route(
                coordinates=coordinates,
                distance_meters=float(summary.get("distance", 0.0)),
                duration_seconds=float(summary.get("duration", 0.0)),
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            logger.error("Unexpected ORS directions payload shape: %s", type(exc).__name__)
            raise RoutingServiceError() from exc

    def geocode_locality(self, city: str, state: str) -> LatLng | None:
        """Structured geocode of a US city. Only used offline by the station import command."""
        params = {"locality": city, "region": state, "country": "US", "size": 1}
        data = self._request("GET", "/search/structured", params=params, geocode=True)
        features = data.get("features") or []
        if not features:
            return None
        lng, lat = features[0]["geometry"]["coordinates"][:2]
        return LatLng(lat=float(lat), lng=float(lng))

    def _request(
        self, method: str, path: str, geocode: bool = False, **kwargs: Any
    ) -> dict[str, Any]:
        if not self._api_key:
            logger.error("ORS_API_KEY is not configured.")
            raise RoutingServiceUnavailableError("The routing service is not configured.")
        base_url = self._geocode_base_url if geocode else self._base_url
        try:
            response = self._session.request(
                method, f"{base_url}{path}", timeout=self._timeout, **kwargs
            )
        except requests.Timeout as exc:
            logger.warning("ORS request timed out: %s %s", method, path)
            raise RoutingServiceUnavailableError() from exc
        except requests.RequestException as exc:
            logger.warning("ORS request failed: %s %s (%s)", method, path, type(exc).__name__)
            raise RoutingServiceUnavailableError() from exc

        if response.ok:
            try:
                return response.json()
            except ValueError as exc:
                raise RoutingServiceError() from exc

        error_code = self._error_code(response)
        logger.warning(
            "ORS returned HTTP %s (code %s) for %s %s",
            response.status_code,
            error_code,
            method,
            path,
        )
        if error_code in _ROUTE_NOT_FOUND_CODES or response.status_code == 404:
            raise RouteNotFoundError()
        if response.status_code in (429, 502, 503, 504):
            raise RoutingServiceUnavailableError()
        raise RoutingServiceError()

    @staticmethod
    def _error_code(response: requests.Response) -> int | None:
        try:
            error = response.json().get("error")
        except ValueError:
            return None
        return error.get("code") if isinstance(error, dict) else None
