from decimal import Decimal

import pytest
from django.core.cache import cache

from apps.routing.services.route_planner import get_ors_client
from apps.stations.models import FuelStation
from apps.stations.services.station_index import get_station_index


@pytest.fixture(autouse=True)
def _isolate_process_caches():
    cache.clear()
    get_station_index.cache_clear()
    get_ors_client.cache_clear()
    yield
    cache.clear()
    get_station_index.cache_clear()
    get_ors_client.cache_clear()


@pytest.fixture
def make_station(db):
    counter = iter(range(1, 100_000))

    def _make(lat: float, lng: float, price: str, **extra) -> FuelStation:
        opis_id = extra.pop("opis_id", next(counter))
        defaults = {
            "name": f"Station {opis_id}",
            "address": "I-80, EXIT 1",
            "city": "Testville",
            "state": "NE",
            "rack_id": 1,
        }
        defaults.update(extra)
        return FuelStation.objects.create(
            opis_id=opis_id,
            latitude=lat,
            longitude=lng,
            retail_price=Decimal(price),
            **defaults,
        )

    return _make
