import itertools

import pytest

from apps.routing.exceptions import FuelPlanInfeasibleError
from apps.routing.services.fuel_optimizer import (
    FuelCandidate,
    StartTank,
    plan_fuel_stops,
)

RANGE = 500.0


def stations(*specs: tuple[str, float, float]) -> list[FuelCandidate]:
    return [
        FuelCandidate(ref=name, route_mile=mile, price_per_gallon=price)
        for name, mile, price in specs
    ]


def summary(plan) -> list[tuple[str, float]]:
    return [(p.candidate.ref, round(p.miles_of_fuel, 6)) for p in plan]


def cost(plan) -> float:
    return sum(p.miles_of_fuel * p.candidate.price_per_gallon for p in plan)


def brute_force_cost(candidates, total, max_range, first_stop_max=50.0, step=10.0) -> float:
    """Reference optimum: dynamic programming over every fuel level on a 10-mile grid.

    Uses the same empty-start model as the optimiser: the miles driven to the first stop are
    billed at that stop. All station positions must be multiples of `step`.
    """
    inf = float("inf")
    levels = int(max_range / step)
    nodes = sorted(candidates, key=lambda c: c.route_mile)
    destination = FuelCandidate("destination", total, 0.0)
    results = []
    for index, first in enumerate(nodes):
        if first.route_mile > first_stop_max:
            break
        # best[k]: cheapest cost to leave the current node with k*step miles in the tank.
        best = [(k * step + first.route_mile) * first.price_per_gallon for k in range(levels + 1)]
        position = first.route_mile
        for node in [*nodes[index + 1 :], destination]:
            gap_levels = round((node.route_mile - position) / step)
            arrive = [inf] * (levels + 1)
            for k, value in enumerate(best):
                if k >= gap_levels:
                    arrive[k - gap_levels] = min(arrive[k - gap_levels], value)
            if node is destination:
                results.append(min(arrive))
                break
            best = [
                min(arrive[j] + (k - j) * step * node.price_per_gallon for j in range(k + 1))
                for k in range(levels + 1)
            ]
            position = node.route_mile
    return min(results)


def test_short_trip_buys_only_what_is_needed_at_start():
    plan = plan_fuel_stops(stations(("A", 0, 3.0)), total_miles=120, max_range_miles=RANGE)
    assert summary(plan) == [("A", 120.0)]


def test_buys_just_enough_to_reach_a_cheaper_station():
    plan = plan_fuel_stops(
        stations(("A", 0, 4.0), ("B", 200, 3.0)), total_miles=600, max_range_miles=RANGE
    )
    assert summary(plan) == [("A", 200.0), ("B", 400.0)]


def test_fills_up_when_current_station_is_cheapest_in_range():
    plan = plan_fuel_stops(
        stations(("A", 0, 3.0), ("B", 450, 4.0), ("C", 480, 5.0)),
        total_miles=900,
        max_range_miles=RANGE,
    )
    # Fill 500 at A, drive to the cheapest reachable (B) arriving with 50, buy the last 400.
    assert summary(plan) == [("A", 500.0), ("B", 400.0)]


def test_skips_expensive_stations_when_range_allows():
    plan = plan_fuel_stops(
        stations(("A", 0, 3.0), ("X", 100, 9.0), ("Y", 300, 9.0)),
        total_miles=450,
        max_range_miles=RANGE,
    )
    assert summary(plan) == [("A", 450.0)]


def test_empty_start_picks_cheapest_first_stop_within_limit():
    plan = plan_fuel_stops(
        stations(("near", 1, 5.0), ("cheap", 30, 3.0)),
        total_miles=300,
        max_range_miles=RANGE,
        first_stop_max_miles=50,
    )
    # Driving 30 miles to the cheap station (billed there) beats buying at the expensive one.
    assert summary(plan) == [("cheap", 300.0)]


def test_empty_start_without_nearby_station_is_infeasible():
    with pytest.raises(FuelPlanInfeasibleError, match="first 50 miles"):
        plan_fuel_stops(stations(("A", 80, 3.0)), total_miles=300, max_range_miles=RANGE)


def test_full_start_buys_nothing_for_trips_within_range():
    plan = plan_fuel_stops(
        stations(("A", 100, 3.0)), total_miles=480, max_range_miles=RANGE, start_tank=StartTank.FULL
    )
    assert plan == []


def test_full_start_buys_only_the_shortfall():
    plan = plan_fuel_stops(
        stations(("A", 300, 3.0)), total_miles=700, max_range_miles=RANGE, start_tank=StartTank.FULL
    )
    assert summary(plan) == [("A", 200.0)]


def test_gap_larger_than_range_is_infeasible():
    with pytest.raises(FuelPlanInfeasibleError, match="route mile 100"):
        plan_fuel_stops(
            stations(("A", 0, 3.0), ("B", 100, 3.0), ("C", 700, 3.0)),
            total_miles=900,
            max_range_miles=RANGE,
        )


def test_total_purchased_fuel_covers_the_whole_trip_when_starting_empty():
    plan = plan_fuel_stops(
        stations(*[(f"S{i}", i * 90.0, 3.0 + (i * 7 % 5) / 10) for i in range(30)]),
        total_miles=2500,
        max_range_miles=RANGE,
    )
    assert sum(p.miles_of_fuel for p in plan) == pytest.approx(2500)


@pytest.mark.parametrize("seed", range(25))
def test_greedy_matches_exhaustive_optimum(seed):
    import random

    rng = random.Random(seed)
    total = 1200.0
    miles = sorted({0.0, *(float(rng.randrange(10, 1190, 10)) for _ in range(12))})
    candidates = [
        FuelCandidate(ref=f"S{i}", route_mile=m, price_per_gallon=round(rng.uniform(2.8, 4.5), 2))
        for i, m in enumerate(miles)
    ]
    gaps = [b - a for a, b in itertools.pairwise([*miles, total])]
    if max(gaps) > RANGE:
        pytest.skip("random layout is infeasible")
    plan = plan_fuel_stops(candidates, total_miles=total, max_range_miles=RANGE)
    assert cost(plan) == pytest.approx(brute_force_cost(candidates, total, RANGE), rel=1e-9)
