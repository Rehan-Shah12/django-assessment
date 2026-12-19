"""Pure, framework-free geometry helpers (numpy-vectorised)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

EARTH_RADIUS_MILES = 3958.7613
METERS_PER_MILE = 1609.344

# Approximate bounding boxes: contiguous US, Alaska, Hawaii. (min_lat, max_lat, min_lng, max_lng)
US_BOUNDING_BOXES: tuple[tuple[float, float, float, float], ...] = (
    (24.396308, 49.384358, -124.848974, -66.885444),
    (51.214183, 71.538800, -179.148909, -129.979511),
    (18.910361, 22.235500, -160.247100, -154.806773),
)


@dataclass(frozen=True, slots=True)
class LatLng:
    lat: float
    lng: float


def is_within_us(point: LatLng) -> bool:
    return any(
        min_lat <= point.lat <= max_lat and min_lng <= point.lng <= max_lng
        for min_lat, max_lat, min_lng, max_lng in US_BOUNDING_BOXES
    )


def haversine_miles(lat1, lng1, lat2, lng2) -> np.ndarray:
    """Great-circle distance in miles. Accepts scalars or broadcastable numpy arrays (degrees)."""
    lat1, lng1, lat2, lng2 = map(np.radians, (lat1, lng1, lat2, lng2))
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def cumulative_miles(points: np.ndarray) -> np.ndarray:
    """Distance along a polyline of (lat, lng) rows, starting at 0."""
    if len(points) < 2:
        return np.zeros(len(points))
    steps = haversine_miles(points[:-1, 0], points[:-1, 1], points[1:, 0], points[1:, 1])
    return np.concatenate(([0.0], np.cumsum(steps)))


def resample_polyline(
    points: np.ndarray, miles: np.ndarray, step_miles: float
) -> tuple[np.ndarray, np.ndarray]:
    """Resample a (lat, lng) polyline to points spaced ~step_miles apart along its length."""
    total = float(miles[-1])
    targets = np.append(np.arange(0.0, total, step_miles), total)
    lat = np.interp(targets, miles, points[:, 0])
    lng = np.interp(targets, miles, points[:, 1])
    return np.column_stack((lat, lng)), targets


def simplify_polyline(points: np.ndarray, tolerance_deg: float) -> np.ndarray:
    """Ramer-Douglas-Peucker simplification (iterative, so long routes cannot hit recursion
    limits). Used only to keep the map payload small; it never feeds the fuel calculation."""
    n = len(points)
    if n < 3:
        return points
    keep = np.zeros(n, dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, n - 1)]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        start, end = points[first], points[last]
        offsets = points[first + 1 : last] - start
        direction = end - start
        length = np.hypot(*direction)
        if length == 0:
            distances = np.hypot(offsets[:, 0], offsets[:, 1])
        else:
            cross = direction[0] * offsets[:, 1] - direction[1] * offsets[:, 0]
            distances = np.abs(cross) / length
        index = int(np.argmax(distances))
        if distances[index] > tolerance_deg:
            split = first + 1 + index
            keep[split] = True
            stack.extend(((first, split), (split, last)))
    return points[keep]
