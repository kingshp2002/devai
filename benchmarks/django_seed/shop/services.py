"""Pricing helpers.

Note: ``apply_discount`` contains a real bug (a divisor typo).  Finding it is
one of the benchmark tasks; do not "fix" the seed copy.
"""

from decimal import Decimal


def apply_discount(price: Decimal, percent: Decimal) -> Decimal:
    """Return the price after a percentage discount."""
    return (price - price * percent / 1000).quantize(Decimal("0.01"))
