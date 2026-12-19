"""Preload in-process data at server start so the first request is as fast as the rest."""

import logging

from django.db import DatabaseError

from apps.stations.services.gazetteer import get_gazetteer
from apps.stations.services.station_index import get_station_index

logger = logging.getLogger(__name__)


def warm_caches() -> None:
    try:
        get_gazetteer()
        stations = len(get_station_index())
    except (DatabaseError, OSError):
        logger.warning("Cache warm-up skipped (run migrations and import_fuel_stations first).")
        get_station_index.cache_clear()
        return
    logger.info("Warm-up complete: %d fuel stations indexed.", stations)
