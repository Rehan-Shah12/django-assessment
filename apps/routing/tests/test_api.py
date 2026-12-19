"""End-to-end API tests. ORS is mocked with `responses`; no network access is needed."""

from decimal import Decimal
from unittest import mock

import pytest
import requests
import responses
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework.throttling import AnonRateThrottle

ORS_DIRECTIONS_URL = "https://ors.test/v2/directions/driving-car/geojson"
START = "40.0,-100.0"
FINISH = "40.0,-88.0"  # ~630 road miles due east along latitude 40


def ors_route(
    lat: float = 40.0, lng_from: float = -100.0, lng_to: float = -88.0, points: int = 600
):
    step = (lng_to - lng_from) / (points - 1)
    coordinates = [[lng_from + i * step, lat] for i in range(points)]
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": coordinates},
                "properties": {"summary": {"distance": 1_022_000.0, "duration": 33_000.0}},
            }
        ],
    }


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def corridor_stations(make_station):
    """Stations along latitude 40, plus one far off the route that must be ignored."""
    return {
        "start": make_station(40.01, -99.95, "3.900", name="Expensive Start", opis_id=1),
        "cheap_west": make_station(39.99, -99.80, "3.100", name="Cheap West", opis_id=2),
        "middle": make_station(40.02, -95.00, "3.500", name="Middle", opis_id=3),
        "cheap_east": make_station(40.00, -93.00, "2.900", name="Cheap East", opis_id=4),
        "off_route": make_station(42.00, -94.00, "1.000", name="Far Away", opis_id=5),
    }


def plan_url(**params):
    query = {"start": START, "finish": FINISH, **params}
    return reverse("routing:route-plan"), query


@responses.activate
@pytest.mark.django_db
def test_route_plan_happy_path(api, corridor_stations):
    responses.post(ORS_DIRECTIONS_URL, json=ors_route())
    url, query = plan_url()

    response = api.get(url, query)

    assert response.status_code == 200, response.content
    body = response.json()
    names = [stop["name"] for stop in body["fuel_stops"]]
    assert names == ["Cheap West", "Cheap East"]
    assert "Far Away" not in names
    assert body["distance_miles"] == pytest.approx(635.0, abs=0.5)
    assert Decimal(body["total_gallons"]) == pytest.approx(Decimal("63.5"), abs=Decimal("0.01"))
    assert Decimal(body["total_fuel_cost"]) == sum(Decimal(s["cost"]) for s in body["fuel_stops"])
    assert body["meta"]["routing_api_calls"] == 1
    assert body["meta"]["route_cached"] is False
    assert body["map"]["type"] == "FeatureCollection"
    kinds = [f["properties"]["kind"] for f in body["map"]["features"]]
    assert kinds.count("fuel_stop") == 2 and "route" in kinds
    assert body["map_url"].startswith("http://testserver/api/v1/route-plan/map/?")
    assert body["assumptions"]["vehicle_mpg"] == 10.0

    sent = responses.calls[0].request
    assert sent.headers["Authorization"] == "test-ors-key"
    assert "test-ors-key" not in response.content.decode()


@responses.activate
@pytest.mark.django_db
def test_repeat_request_is_served_from_cache_without_routing_call(api, corridor_stations):
    responses.post(ORS_DIRECTIONS_URL, json=ors_route())
    url, query = plan_url()

    api.get(url, query)
    second = api.get(url, query).json()
    map_page = api.get(reverse("routing:route-plan-map"), query)

    assert len(responses.calls) == 1
    assert second["meta"]["routing_api_calls"] == 0
    assert second["meta"]["route_cached"] is True
    assert map_page.status_code == 200


@responses.activate
@pytest.mark.django_db
def test_full_start_tank_buys_less_fuel(api, corridor_stations):
    responses.post(ORS_DIRECTIONS_URL, json=ors_route())
    url, query = plan_url(start_tank="full")

    body = api.get(url, query).json()

    assert Decimal(body["total_gallons"]) < Decimal("20")
    assert body["assumptions"]["start_tank"] == "full"


@responses.activate
@pytest.mark.django_db
def test_city_state_input_is_resolved_locally(api, corridor_stations):
    responses.post(ORS_DIRECTIONS_URL, json=ors_route())

    response = api.get(
        reverse("routing:route-plan"), {"start": "Chicago, IL", "finish": "St. Louis, MO"}
    )

    body = response.json()
    assert body["start"]["label"] == "Chicago, IL"
    assert body["finish"]["label"] == "St. Louis, MO"
    sent_coordinates = responses.calls[0].request.body
    assert b"-87.68" in sent_coordinates


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"finish": FINISH}, "start"),
        ({"start": "Atlantis, ZZ", "finish": FINISH}, "start"),
        ({"start": "51.5,-0.12", "finish": FINISH}, "start"),  # London
        ({"start": "not a place", "finish": FINISH}, "start"),
        ({"start": START, "finish": START}, "finish"),
        ({"start": START, "finish": FINISH, "start_tank": "half"}, "start_tank"),
        ({"start": "x" * 500, "finish": FINISH}, "start"),
    ],
)
def test_invalid_input_returns_400_with_error_envelope(api, params, field):
    response = api.get(reverse("routing:route-plan"), params)

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert field in error["details"]


@responses.activate
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("ors_status", "ors_body", "expected_status", "expected_code"),
    [
        (404, {"error": {"code": 2010, "message": "Could not find routable point"}}, 422,
         "route_not_found"),
        (400, {"error": {"code": 2004, "message": "Route too long"}}, 422, "route_not_found"),
        (429, {"error": "Rate limit exceeded"}, 503, "routing_service_unavailable"),
        (503, {"error": "down"}, 503, "routing_service_unavailable"),
        (403, {"error": "Access denied"}, 502, "routing_service_error"),
    ],
)  # fmt: skip
def test_upstream_errors_are_mapped_without_leaking_details(
    api, corridor_stations, ors_status, ors_body, expected_status, expected_code
):
    responses.post(ORS_DIRECTIONS_URL, json=ors_body, status=ors_status)
    url, query = plan_url()

    response = api.get(url, query)

    assert response.status_code == expected_status
    assert response.json()["error"]["code"] == expected_code
    assert "message" in response.json()["error"]
    assert str(ors_body) not in response.content.decode()


@responses.activate
@pytest.mark.django_db
def test_routing_timeout_returns_503(api, corridor_stations):
    responses.post(ORS_DIRECTIONS_URL, body=requests.exceptions.ConnectTimeout())
    url, query = plan_url()

    response = api.get(url, query)

    assert response.status_code == 503


@responses.activate
@pytest.mark.django_db
def test_route_without_stations_returns_422(api):
    responses.post(ORS_DIRECTIONS_URL, json=ors_route())
    url, query = plan_url()

    response = api.get(url, query)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "fuel_plan_infeasible"


@pytest.mark.django_db
def test_missing_api_key_returns_503(api, corridor_stations, settings):
    settings.OPENROUTESERVICE = {**settings.OPENROUTESERVICE, "API_KEY": ""}
    url, query = plan_url()

    response = api.get(url, query)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "routing_service_unavailable"


@responses.activate
@pytest.mark.django_db
def test_map_page_is_rendered_with_strict_csp_nonce(api, corridor_stations):
    responses.post(ORS_DIRECTIONS_URL, json=ors_route())
    _, query = plan_url()

    response = api.get(reverse("routing:route-plan-map"), query)

    assert response.status_code == 200
    html = response.content.decode()
    csp = response.headers["Content-Security-Policy"]
    nonce = csp.split("'nonce-")[1].split("'")[0]
    assert f'nonce="{nonce}"' in html
    assert "unsafe-inline" not in csp
    assert "Cheap East" in html
    assert 'id="route-data"' in html


@pytest.mark.django_db
def test_map_page_shows_friendly_error(api):
    response = api.get(reverse("routing:route-plan-map"), {"start": "nowhere", "finish": FINISH})

    assert response.status_code == 400
    assert "Route map unavailable" in response.content.decode()


@pytest.mark.django_db
def test_anonymous_requests_are_throttled(api):
    with mock.patch.object(AnonRateThrottle, "THROTTLE_RATES", {"anon": "2/min"}):
        statuses = [api.get(reverse("routing:route-plan")).status_code for _ in range(3)]

    assert statuses == [400, 400, 429]


def test_healthz(client):
    assert client.get("/healthz/").json() == {"status": "ok"}


@pytest.mark.django_db
def test_openapi_schema_is_served(client):
    response = client.get("/api/schema/")
    assert response.status_code == 200
    assert b"/api/v1/route-plan/" in response.content
