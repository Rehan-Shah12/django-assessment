import numpy as np
import pytest

from apps.common.geo import (
    LatLng,
    cumulative_miles,
    haversine_miles,
    is_within_us,
    resample_polyline,
    simplify_polyline,
)
from apps.routing.exceptions import LocationNotFoundError
from apps.routing.services.location_resolver import resolve_location


def test_haversine_known_distance():
    # One degree of latitude along a meridian is ~69.09 miles.
    assert haversine_miles(40.0, -100.0, 41.0, -100.0) == pytest.approx(69.09, abs=0.01)


def test_resample_preserves_length_and_endpoints():
    points = np.array([[40.0, -100.0], [40.0, -99.0], [41.0, -99.0]])
    miles = cumulative_miles(points)
    dense, dense_miles = resample_polyline(points, miles, 1.0)
    assert dense_miles[-1] == pytest.approx(miles[-1])
    assert np.allclose(dense[0], points[0]) and np.allclose(dense[-1], points[-1])
    assert np.diff(dense_miles).max() <= 1.0 + 1e-9


def test_simplify_drops_collinear_points_but_keeps_corners():
    points = np.array([[0.0, 0.0], [0.0, 1.0], [0.0, 2.0], [1.0, 2.0]])
    assert simplify_polyline(points, 0.001).tolist() == [[0.0, 0.0], [0.0, 2.0], [1.0, 2.0]]


@pytest.mark.parametrize(
    ("point", "expected"),
    [
        (LatLng(41.88, -87.63), True),  # Chicago
        (LatLng(61.22, -149.90), True),  # Anchorage
        (LatLng(21.31, -157.86), True),  # Honolulu
        (LatLng(51.51, -0.13), False),  # London
        (LatLng(-33.87, 151.21), False),  # Sydney
    ],
)
def test_is_within_us(point, expected):
    assert is_within_us(point) is expected


@pytest.mark.parametrize(
    ("query", "label"),
    [
        ("Chicago, IL", "Chicago, IL"),
        ("  chicago ,  il ", "Chicago, IL"),
        ("St. Louis, MO", "St. Louis, MO"),
        ("Saint Louis, MO, USA", "St. Louis, MO"),
        ("Nashville, TN", "Nashville-Davidson, TN"),
        ("Winston Salem, NC", "Winston-Salem, NC"),
    ],
)
def test_resolve_city_state(query, label):
    assert resolve_location(query).label == label


def test_resolve_coordinates():
    resolved = resolve_location("41.8781, -87.6298")
    assert resolved.point == LatLng(41.8781, -87.6298)


@pytest.mark.parametrize(
    "query", ["", "Chicago", "Springfield, XX", "48.85,2.35", "95,10", "<script>, IL"]
)
def test_resolve_rejects_bad_input(query):
    with pytest.raises(LocationNotFoundError):
        resolve_location(query)
