"""Cheapest refuelling plan along a fixed route (pure Python, no Django).

Problem: stations sit at known distances along the route, each with a price per gallon. The tank
holds `max_range_miles` worth of fuel. Choose where to stop and how much to buy so the trip is
completed at minimum cost.

Greedy strategy (optimal for linear prices on a fixed route):
  At each stop, look at everything reachable on the current tank capacity.
  * If a cheaper station (or the destination) is reachable, buy only enough to get to the
    *nearest* cheaper one: any fuel bought here beyond that could be bought cheaper there.
  * Otherwise this is the cheapest fuel within reach: fill the tank, then go to the cheapest
    station in range to continue the same reasoning.

Work is done in "miles of fuel" (gallons = miles / mpg) to keep the arithmetic simple.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from apps.routing.exceptions import FuelPlanInfeasibleError

_EPSILON = 1e-9


class StartTank(StrEnum):
    EMPTY = "empty"
    FULL = "full"


@dataclass(frozen=True, slots=True)
class FuelCandidate:
    """A station on the route. `ref` is an opaque handle handed back in the result."""

    ref: object
    route_mile: float
    price_per_gallon: float


@dataclass(frozen=True, slots=True)
class FuelPurchase:
    candidate: FuelCandidate
    miles_of_fuel: float

    def gallons(self, mpg: float) -> float:
        return self.miles_of_fuel / mpg


@dataclass(frozen=True, slots=True)
class _Node:
    mile: float
    price: float
    candidate: FuelCandidate | None  # None for the virtual start and the destination


def plan_fuel_stops(
    candidates: Sequence[FuelCandidate],
    total_miles: float,
    max_range_miles: float,
    start_tank: StartTank = StartTank.EMPTY,
    first_stop_max_miles: float = 50.0,
) -> list[FuelPurchase]:
    """Return the purchases, in route order, that minimise total fuel cost.

    * ``StartTank.FULL``: the vehicle leaves with ``max_range_miles`` of fuel already paid for.
    * ``StartTank.EMPTY``: the vehicle leaves (practically) empty. The fuel burned getting to the
      first stop is billed at that stop's price, so purchases cover the *whole* trip. Every
      station within ``first_stop_max_miles`` is tried as the first stop and the cheapest
      overall plan wins.
    """
    if total_miles <= 0:
        return []
    ordered = sorted(
        (c for c in candidates if 0 <= c.route_mile <= total_miles),
        key=lambda c: (c.route_mile, c.price_per_gallon),
    )
    destination = _Node(total_miles, 0.0, None)  # price 0: arriving is always "cheaper"

    if start_tank is StartTank.FULL:
        nodes = [_Node(0.0, float("inf"), None)]
        nodes += [_Node(c.route_mile, c.price_per_gallon, c) for c in ordered]
        nodes.append(destination)
        return _greedy(nodes, start_fuel=max_range_miles, max_range=max_range_miles)

    nodes = [_Node(c.route_mile, c.price_per_gallon, c) for c in ordered] + [destination]
    first_stop_indices = [
        i for i, n in enumerate(nodes[:-1]) if n.mile <= min(first_stop_max_miles, total_miles)
    ]
    if not first_stop_indices:
        raise FuelPlanInfeasibleError(
            f"No fuel station found within the first {first_stop_max_miles:.0f} miles of the "
            "route to fill up an empty tank."
        )

    best_plan: list[FuelPurchase] | None = None
    best_cost = float("inf")
    last_error: FuelPlanInfeasibleError | None = None
    for index in first_stop_indices:
        try:
            # Negative start fuel = miles already driven to reach this first stop.
            plan = _greedy(nodes[index:], start_fuel=-nodes[index].mile, max_range=max_range_miles)
        except FuelPlanInfeasibleError as exc:
            last_error = exc
            continue
        cost = sum(p.miles_of_fuel * p.candidate.price_per_gallon for p in plan)
        if cost < best_cost - _EPSILON:
            best_plan, best_cost = plan, cost
    if best_plan is None:
        raise last_error or FuelPlanInfeasibleError()
    return best_plan


def _greedy(nodes: Sequence[_Node], start_fuel: float, max_range: float) -> list[FuelPurchase]:
    miles = [n.mile for n in nodes]
    purchases: list[FuelPurchase] = []
    fuel = start_fuel
    i = 0
    last = len(nodes) - 1
    while i < last:
        here = nodes[i]
        reach_end = bisect.bisect_right(miles, here.mile + max_range + _EPSILON)
        reachable = range(i + 1, reach_end)
        if not reachable:
            raise FuelPlanInfeasibleError(
                f"No fuel station within {max_range:.0f} miles after route mile "
                f"{here.mile:.0f}; the gap is larger than the vehicle's range."
            )
        cheaper = next((j for j in reachable if nodes[j].price < here.price), None)
        if cheaper is not None:
            target = cheaper
            buy = max(0.0, (nodes[target].mile - here.mile) - fuel)
        else:
            target = min(reachable, key=lambda j: (nodes[j].price, -nodes[j].mile))
            buy = max_range - fuel

        if buy > _EPSILON:
            if here.candidate is None:
                # Only the virtual full-tank start has no candidate; it cannot sell fuel.
                raise FuelPlanInfeasibleError(
                    f"No fuel station within {max_range:.0f} miles of the start."
                )
            purchases.append(FuelPurchase(here.candidate, buy))
            fuel += buy
        fuel -= nodes[target].mile - here.mile
        i = target
    return purchases
