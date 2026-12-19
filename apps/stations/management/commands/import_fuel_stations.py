import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.common.geo import LatLng
from apps.routing.exceptions import RoutePlanningError
from apps.routing.services.ors_client import OpenRouteServiceClient
from apps.stations.services import importer
from apps.stations.services.gazetteer import get_gazetteer
from apps.stations.services.station_index import get_station_index

ORS_GEOCODE_MIN_INTERVAL_SECONDS = 0.7  # ORS free tier allows 100 geocode requests per minute.


class Command(BaseCommand):
    help = (
        "Import the OPIS fuel price CSV: keep US stations, merge duplicate OPIS IDs (lowest "
        "price wins), geocode each station from its city/state using the bundled US Census "
        "Gazetteer, and upsert into the database. Safe to re-run."
    )

    def add_arguments(self, parser):
        parser.add_argument("--csv", type=Path, default=settings.FUEL_PRICES_CSV)
        parser.add_argument(
            "--overrides",
            type=Path,
            default=settings.STATION_GEOCODE_OVERRIDES_CSV,
            help="CSV of city,state,latitude,longitude used for cities not in the Gazetteer.",
        )
        parser.add_argument(
            "--geocode-missing",
            action="store_true",
            help="Geocode cities missing from the Gazetteer with ORS (one-off, rate limited) "
            "and append the results to the overrides file.",
        )

    def handle(self, *args, **options):
        csv_path: Path = options["csv"]
        overrides_path: Path = options["overrides"]
        if not csv_path.exists():
            raise CommandError(f"CSV not found: {csv_path}")

        report = importer.ImportReport()
        try:
            stations = importer.parse_csv(csv_path, report)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        gazetteer = get_gazetteer()
        overrides = importer.load_overrides(overrides_path)
        resolved, unresolved = importer.resolve_coordinates(stations.values(), gazetteer, overrides)

        if unresolved and options["geocode_missing"]:
            found = importer.geocode_missing(unresolved, self._rate_limited_geocoder())
            importer.append_overrides(overrides_path, found)
            self.stdout.write(f"Geocoded {len(found)} additional cities via ORS.")
            overrides = importer.load_overrides(overrides_path)
            resolved, unresolved = importer.resolve_coordinates(
                stations.values(), gazetteer, overrides
            )

        report.imported, report.removed = importer.save_stations(resolved)
        report.unresolved = unresolved
        get_station_index.cache_clear()
        self._print_report(report)

    def _rate_limited_geocoder(self):
        client = OpenRouteServiceClient.from_settings()
        last_call = 0.0

        def geocode(city: str, state: str) -> LatLng | None:
            nonlocal last_call
            wait = ORS_GEOCODE_MIN_INTERVAL_SECONDS - (time.monotonic() - last_call)
            if wait > 0:
                time.sleep(wait)
            last_call = time.monotonic()
            try:
                return client.geocode_locality(city, state)
            except RoutePlanningError as exc:
                self.stderr.write(f"  geocode failed for {city}, {state}: {exc.message}")
                return None

        return geocode

    def _print_report(self, report: importer.ImportReport) -> None:
        coverage = report.imported / report.unique_us_stations if report.unique_us_stations else 0
        self.stdout.write(f"Rows read:                {report.rows_read}")
        self.stdout.write(f"Skipped (non-US):         {report.skipped_non_us}")
        self.stdout.write(f"Skipped (invalid):        {report.skipped_invalid}")
        self.stdout.write(f"Duplicate rows merged:    {report.duplicates_merged}")
        self.stdout.write(f"Unique US stations:       {report.unique_us_stations}")
        self.stdout.write(f"Removed (stale):          {report.removed}")
        if report.unresolved:
            cities = sorted({f"{s.city}, {s.state}" for s in report.unresolved})
            self.stdout.write(
                self.style.WARNING(
                    f"Not geocoded ({len(report.unresolved)} stations, {len(cities)} cities); "
                    "run with --geocode-missing to resolve them."
                )
            )
        self.stdout.write(
            self.style.SUCCESS(f"Imported {report.imported} stations ({coverage:.1%} coverage).")
        )
