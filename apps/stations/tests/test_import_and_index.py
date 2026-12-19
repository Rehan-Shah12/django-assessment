from decimal import Decimal
from io import StringIO

import numpy as np
import pytest
from django.core.management import CommandError, call_command

from apps.common.geo import cumulative_miles, resample_polyline
from apps.stations.models import FuelStation
from apps.stations.services.station_index import get_station_index

CSV_HEADER = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"


def write_csv(tmp_path, body: str):
    path = tmp_path / "prices.csv"
    path.write_text(CSV_HEADER + body, encoding="utf-8")
    return path


def run_import(csv_path, tmp_path) -> str:
    out = StringIO()
    call_command(
        "import_fuel_stations",
        csv=csv_path,
        overrides=tmp_path / "overrides.csv",
        stdout=out,
    )
    return out.getvalue()


@pytest.mark.django_db
def test_import_cleans_dedupes_geocodes_and_is_idempotent(tmp_path):
    csv_path = write_csv(
        tmp_path,
        '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283 & US-69",Big Cabin,OK,307,3.00733333\n'
        '20,PILOT TRAVEL CENTER #1243,"I-8, EXIT 119",Gila Bend,AZ,930,3.899\n'
        '20,PILOT #1243,"I-8, EXIT 119",Gila Bend,AZ,930,3.799\n'
        "30,CANADIAN STOP,Hwy 1,Calgary,AB,1,1.50\n"
        "31,BROKEN PRICE,Hwy 2,Tulsa,OK,1,abc\n"
        "32,MYSTERY STOP,Hwy 3,Notarealplace,TX,1,3.00\n",
    )

    output = run_import(csv_path, tmp_path)

    assert FuelStation.objects.count() == 2
    pilot = FuelStation.objects.get(opis_id=20)
    assert pilot.retail_price == Decimal("3.79900")  # cheapest duplicate wins
    assert pilot.latitude == pytest.approx(32.95, abs=0.1)
    assert "Skipped (non-US):         1" in output
    assert "Skipped (invalid):        1" in output
    assert "Notarealplace" not in output and "Not geocoded (1 stations" in output

    run_import(csv_path, tmp_path)
    assert FuelStation.objects.count() == 2


@pytest.mark.django_db
def test_reimport_removes_stations_no_longer_listed(tmp_path):
    run_import(write_csv(tmp_path, "7,A,x,Big Cabin,OK,1,3.0\n8,B,x,Tulsa,OK,1,3.1\n"), tmp_path)
    run_import(write_csv(tmp_path, "7,A,x,Big Cabin,OK,1,2.9\n"), tmp_path)

    assert list(FuelStation.objects.values_list("opis_id", "retail_price")) == [
        (7, Decimal("2.90000"))
    ]


@pytest.mark.django_db
def test_overrides_file_resolves_unknown_cities(tmp_path):
    (tmp_path / "overrides.csv").write_text(
        "city,state,latitude,longitude\nNotarealplace,TX,31.0,-100.0\n", encoding="utf-8"
    )
    run_import(write_csv(tmp_path, "32,MYSTERY STOP,Hwy 3,Notarealplace,TX,1,3.00\n"), tmp_path)

    assert FuelStation.objects.get(opis_id=32).latitude == 31.0


def test_import_rejects_csv_with_missing_columns(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("id,price\n1,2\n", encoding="utf-8")
    with pytest.raises(CommandError, match="missing columns"):
        call_command("import_fuel_stations", csv=path, overrides=tmp_path / "o.csv")


@pytest.mark.django_db
def test_station_index_finds_stations_in_corridor_sorted_by_route_mile(make_station):
    make_station(40.00, -90.0, "3.0", name="east")
    make_station(40.03, -99.0, "3.0", name="west")  # ~2 miles off the route
    make_station(40.50, -95.0, "3.0", name="too far")  # ~35 miles off the route
    points = np.array([[40.0, lng] for lng in np.linspace(-100, -88, 200)])
    dense, miles = resample_polyline(points, cumulative_miles(points), 1.0)

    found = get_station_index().stations_along_route(dense, miles, corridor_miles=5)

    assert [c.station.name for c in found] == ["west", "east"]
    assert found[0].offset_miles == pytest.approx(2.07, abs=0.5)
    assert found[0].route_mile == pytest.approx(53, abs=2)
