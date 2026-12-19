from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class FuelStation(models.Model):
    """A truck stop from the OPIS price list, with coordinates resolved at import time."""

    opis_id = models.PositiveIntegerField(unique=True, help_text="OPIS Truckstop ID")
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.PositiveIntegerField(null=True, blank=True)
    retail_price = models.DecimalField(
        max_digits=8,
        decimal_places=5,
        validators=[MinValueValidator(0)],
        help_text="USD per gallon (lowest listed price for this station)",
    )
    latitude = models.FloatField(validators=[MinValueValidator(-90), MaxValueValidator(90)])
    longitude = models.FloatField(validators=[MinValueValidator(-180), MaxValueValidator(180)])
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["state", "city", "name"]
        indexes = [models.Index(fields=["latitude", "longitude"], name="station_lat_lng_idx")]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state})"
