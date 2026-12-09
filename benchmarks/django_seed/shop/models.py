from decimal import Decimal

from django.db import models


class Product(models.Model):
    """A product in the catalogue."""

    name = models.CharField(max_length=120)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.name

    def price_with_tax(self, rate: Decimal = Decimal("0.09")) -> Decimal:
        return (self.price * (1 + rate)).quantize(Decimal("0.01"))
