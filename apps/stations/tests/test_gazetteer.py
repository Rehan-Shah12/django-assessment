import pytest

from apps.stations.services.gazetteer import (
    Gazetteer,
    normalize_place_name,
    strip_legal_descriptor,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("St. Louis", "SAINT LOUIS"),
        ("Ft Worth", "FORT WORTH"),
        ("Winston-Salem", "WINSTON SALEM"),
        ("Coeur d'Alene", "COEUR DALENE"),
        ("Española", "ESPANOLA"),
    ],
)
def test_normalize_place_name(raw, expected):
    assert normalize_place_name(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Abbeville city", "Abbeville"),
        ("Lake of the Woods CDP", "Lake of the Woods"),
        ("Nashville-Davidson metropolitan government (balance)", "Nashville-Davidson"),
        ("Autaugaville CCD", "Autaugaville"),
    ],
)
def test_strip_legal_descriptor(raw, expected):
    assert strip_legal_descriptor(raw) == expected


def row(name, state="TX", lat="30", lng="-97", funcstat="A", aland="100"):
    return {"USPS": state, "NAME": name, "FUNCSTAT": funcstat, "ALAND": aland,
            "INTPTLAT": lat, "INTPTLONG": lng}  # fmt: skip


def test_lookup_priorities_and_aliases():
    places = [
        row("Springfield CDP", lat="1", funcstat="S", aland="999"),
        row("Springfield city", lat="2", funcstat="A", aland="10"),
        row("Town of Pecos city", lat="3"),
        row("McCalla CDP", lat="4"),
        row("Paris city", state="ON"),  # non-US, ignored
    ]
    subdivisions = [row("Springfield town", lat="9"), row("Wrentham town", state="MA", lat="5")]
    gazetteer = Gazetteer.from_sources([places, subdivisions])

    assert gazetteer.lookup("Springfield", "TX").latitude == 2  # incorporated place wins
    assert gazetteer.lookup("pecos", "tx").latitude == 3  # "Town of" prefix alias
    assert gazetteer.lookup("Mc Calla", "TX").latitude == 4  # space-insensitive fallback
    assert gazetteer.lookup("Wrentham", "MA").latitude == 5  # county subdivision fallback
    assert gazetteer.lookup("Paris", "ON") is None
    assert gazetteer.lookup("Nowhere", "TX") is None
