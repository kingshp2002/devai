from decimal import Decimal

from django.test import TestCase

from shop.models import Product
from shop.services import apply_discount


class ProductTests(TestCase):
    def test_str_is_name(self):
        product = Product(name="Lamp", price=Decimal("10.00"))
        self.assertEqual(str(product), "Lamp")

    def test_discount_price_is_lower(self):
        self.assertLess(apply_discount(Decimal("100.00"), Decimal("10")), Decimal("100.00"))
