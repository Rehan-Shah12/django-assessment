"""Parse, clean, geocode and load the OPIS fuel price CSV into the database."""

from __future__ import annotations

import csv
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.db import transaction

from apps.common.geo import LatLng, is_within_us
from apps.stations.constants import US_STATE_CODES
from apps.stations.models import FuelStation
from apps.stations.services.gazetteer import Gazetteer, normalize_place_name

logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = {
    "OPIS Truckstop ID",
    "Truckstop Name",
    "Address",
    "City",
    "State",
    "Rack ID",
    "Retail Price",
}
OVERRIDE_COLUMNS = ["city", "state", "latitude", "longitude"]

CityKey = tuple[str, str]  # (normalised city, state)


@dataclass
class StationRow:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    rack_id: int | None
    retail_price: Decimal

    @property
    def city_key(self) -> CityKey:
        return normalize_place_name(self.city), self.state


@dataclass
class ImportReport:
    rows_read: int = 0
    skipped_non_us: int = 0
    skipped_invalid: int = 0
    duplicates_merged: int = 0
    imported: int = 0
    removed: int = 0
    unresolved: list[StationRow] = field(default_factory=list)

    @property
    def unique_us_stations(self) -> int:
        return self.imported + len(self.unresolved)


def parse_csv(path: Path, report: ImportReport) -> dict[int, StationRow]:
    """Read the CSV, keep US rows only and collapse duplicate OPIS IDs to the cheapest price."""
    stations: dict[int, StationRow] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"CSV is missing columns: {', '.join(sorted(missing))}")
        for raw in reader:
            report.rows_read += 1
            row = {k: (v or "").strip() for k, v in raw.items() if k}
            state = row["State"].upper()
            if state not in US_STATE_CODES:
                report.skipped_non_us += 1
                continue
            try:
                parsed = StationRow(
                    opis_id=int(row["OPIS Truckstop ID"]),
                    name=row["Truckstop Name"][:255],
                    address=row["Address"][:255],
                    city=row["City"][:100],
                    state=state,
                    rack_id=int(row["Rack ID"]) if row["Rack ID"] else None,
                    retail_price=Decimal(row["Retail Price"]),
                )
            except (ValueError, InvalidOperation):
                report.skipped_invalid += 1
                continue
            if not parsed.city or parsed.retail_price <= 0:
                report.skipped_invalid += 1
                continue
            existing = stations.get(parsed.opis_id)
            if existing is not None:
                report.duplicates_merged += 1
                if parsed.retail_price >= existing.retail_price:
                    continue
            stations[parsed.opis_id] = parsed
    return stations


def load_overrides(path: Path) -> dict[CityKey, LatLng]:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as handle:
        return {
            (normalize_place_name(r["city"]), r["state"].upper()): LatLng(
                float(r["latitude"]), float(r["longitude"])
            )
            for r in csv.DictReader(handle)
        }


def append_overrides(path: Path, entries: Iterable[tuple[str, str, LatLng]]) -> None:
    is_new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if is_new:
            writer.writerow(OVERRIDE_COLUMNS)
        for city, state, point in entries:
            writer.writerow([city, state, f"{point.lat:.6f}", f"{point.lng:.6f}"])


def resolve_coordinates(
    stations: Iterable[StationRow], gazetteer: Gazetteer, overrides: dict[CityKey, LatLng]
) -> tuple[list[tuple[StationRow, LatLng]], list[StationRow]]:
    resolved, unresolved = [], []
    for station in stations:
        point = overrides.get(station.city_key)
        if point is None:
            place = gazetteer.lookup(station.city, station.state)
            point = LatLng(place.latitude, place.longitude) if place else None
        if point is None:
            unresolved.append(station)
        else:
            resolved.append((station, point))
    return resolved, unresolved


def geocode_missing(
    unresolved: Iterable[StationRow],
    geocode: Callable[[str, str], LatLng | None],
) -> list[tuple[str, str, LatLng]]:
    """Geocode each distinct unresolved (city, state) once, keeping only US results."""
    found: list[tuple[str, str, LatLng]] = []
    seen: set[CityKey] = set()
    for station in unresolved:
        if station.city_key in seen:
            continue
        seen.add(station.city_key)
        point = geocode(station.city, station.state)
        if point is not None and is_within_us(point):
            found.append((station.city, station.state, point))
        else:
            logger.info("No geocode result for %s, %s", station.city, station.state)
    return found


@transaction.atomic
def save_stations(resolved: list[tuple[StationRow, LatLng]]) -> tuple[int, int]:
    """Idempotent upsert keyed on OPIS ID; stations no longer in the file are removed."""
    objects = [
        FuelStation(
            opis_id=row.opis_id,
            name=row.name,
            address=row.address,
            city=row.city,
            state=row.state,
            rack_id=row.rack_id,
            retail_price=row.retail_price,
            latitude=point.lat,
            longitude=point.lng,
        )
        for row, point in resolved
    ]
    FuelStation.objects.bulk_create(
        objects,
        batch_size=500,
        update_conflicts=True,
        unique_fields=["opis_id"],
        update_fields=[
            "name",
            "address",
            "city",
            "state",
            "rack_id",
            "retail_price",
            "latitude",
            "longitude",
            "updated_at",
        ],
    )
    removed, _ = FuelStation.objects.exclude(opis_id__in=[o.opis_id for o in objects]).delete()
    return len(objects), removed
