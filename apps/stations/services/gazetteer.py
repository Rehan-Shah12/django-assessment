"""Offline US place lookup backed by the US Census Bureau Gazetteer files (public domain).

Used for two things, both without any external API call:
* geocoding fuel stations by (city, state) at import time;
* resolving "City, ST" user input to coordinates at request time.

Two Census files are indexed: "places" (cities, towns, villages, CDPs) and, as a fallback,
"county subdivisions" (New England / New York / New Jersey townships that are not places).
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from django.conf import settings

from apps.stations.constants import US_STATE_CODES

_ABBREVIATIONS = {"ST": "SAINT", "STE": "SAINTE", "FT": "FORT", "MT": "MOUNT", "PT": "PORT"}
_BALANCE_SUFFIX = re.compile(r"\s*\(balance\)\s*$", re.IGNORECASE)
_UPPERCASE_DESCRIPTORS = {"CDP", "CCD", "UT"}
_PREFIXES = ("Town of ", "City of ", "Village of ")


def normalize_place_name(name: str) -> str:
    """Canonical key for a city name: ASCII, upper case, no punctuation, common abbreviations
    expanded ("St. Louis" -> "SAINT LOUIS", "Winston-Salem" -> "WINSTON SALEM")."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"[^A-Z0-9 ]+", " ", ascii_name.upper().replace("'", ""))
    return " ".join(_ABBREVIATIONS.get(token, token) for token in cleaned.split())


def _compact(key: str) -> str:
    """ "MC CALLA" / "MCCALLA" and "DE FOREST" / "DEFOREST" share one compact key."""
    return key.replace(" ", "")


def strip_legal_descriptor(name: str) -> str:
    """Drop the Census legal/statistical descriptor from a place name.

    "Abbeville city" -> "Abbeville", "Nashville-Davidson metropolitan government (balance)"
    -> "Nashville-Davidson", "Lake of the Woods CDP" -> "Lake of the Woods".
    """
    tokens = _BALANCE_SUFFIX.sub("", name).split()
    while len(tokens) > 1 and (tokens[-1].islower() or tokens[-1] in _UPPERCASE_DESCRIPTORS):
        tokens.pop()
    return " ".join(tokens)


def _aliases(display_name: str) -> list[tuple[str, int]]:
    """Return (name, exactness) pairs; exact names outrank derived aliases."""
    aliases = [(display_name, 2)]
    for prefix in _PREFIXES:
        if display_name.startswith(prefix):
            aliases.append((display_name.removeprefix(prefix), 2))
    if "-" in display_name:
        aliases.append((display_name.split("-")[0], 1))  # "Nashville-Davidson" -> "Nashville"
    if display_name.endswith(" City"):
        aliases.append((display_name.removesuffix(" City"), 1))  # "Boise City" -> "Boise"
    return aliases


@dataclass(frozen=True, slots=True)
class Place:
    name: str
    state: str
    latitude: float
    longitude: float


Score = tuple[int, int, int, int]


class Gazetteer:
    def __init__(self, exact: dict[tuple[str, str], Place], compact: dict[tuple[str, str], Place]):
        self._exact = exact
        self._compact = compact

    def __len__(self) -> int:
        return len(self._exact)

    @classmethod
    def from_zips(cls, paths: Sequence[Path]) -> Gazetteer:
        """Earlier paths take priority over later ones (places before county subdivisions)."""
        sources = []
        for path in paths:
            with zipfile.ZipFile(path) as archive:
                member = next(n for n in archive.namelist() if n.endswith(".txt"))
                with archive.open(member) as raw:
                    text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
                    sources.append(list(csv.DictReader(text, delimiter="|")))
        return cls.from_sources(sources)

    @classmethod
    def from_sources(cls, sources: Sequence[Iterable[Mapping[str, str]]]) -> Gazetteer:
        """Build the index. When a name repeats within a state the winner is chosen by:
        exact name > alias, earlier source > later, incorporated > statistical, larger area."""
        exact: dict[tuple[str, str], tuple[Score, Place]] = {}
        compact: dict[tuple[str, str], tuple[Score, Place]] = {}
        for source_rank, rows in enumerate(sources):
            for raw_row in rows:
                row = {k.strip(): (v or "").strip() for k, v in raw_row.items() if k}
                state = row["USPS"]
                if state not in US_STATE_CODES:
                    continue
                display_name = strip_legal_descriptor(row["NAME"])
                place = Place(
                    name=display_name,
                    state=state,
                    latitude=float(row["INTPTLAT"]),
                    longitude=float(row["INTPTLONG"]),
                )
                incorporated = int(row.get("FUNCSTAT") == "A")
                land_area = int(row.get("ALAND") or 0)
                for alias, exactness in _aliases(display_name):
                    key = normalize_place_name(alias)
                    score = (exactness, -source_rank, incorporated, land_area)
                    for index, index_key in ((exact, key), (compact, _compact(key))):
                        current = index.get((state, index_key))
                        if current is None or score > current[0]:
                            index[(state, index_key)] = (score, place)
        return cls(
            {k: place for k, (_, place) in exact.items()},
            {k: place for k, (_, place) in compact.items()},
        )

    def lookup(self, city: str, state: str) -> Place | None:
        state = state.strip().upper()
        key = normalize_place_name(city)
        return self._exact.get((state, key)) or self._compact.get((state, _compact(key)))


@lru_cache(maxsize=1)
def get_gazetteer() -> Gazetteer:
    return Gazetteer.from_zips([Path(p) for p in settings.GAZETTEER_ZIPS])
