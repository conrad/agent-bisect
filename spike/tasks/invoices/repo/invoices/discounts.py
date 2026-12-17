from dataclasses import dataclass
from decimal import Decimal

from .money import round_cents


@dataclass(frozen=True)
class PercentOff:
    percent: Decimal  # Decimal("10") means 10%

    def apply(self, remaining: Decimal) -> Decimal:
        return remaining * self.percent / 100


@dataclass(frozen=True)
class FixedOff:
    amount: Decimal

    def apply(self, remaining: Decimal) -> Decimal:
        return min(self.amount, remaining)


def total_discount(subtotal: Decimal, discounts: list) -> Decimal:
    remaining = subtotal
    total = Decimal(0)
    for discount in discounts:
        off = discount.apply(remaining)
        total += off
        remaining -= off
    return round_cents(total)
