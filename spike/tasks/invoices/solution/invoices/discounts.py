from dataclasses import dataclass
from decimal import Decimal

from .money import round_cents


@dataclass(frozen=True)
class PercentOff:
    percent: Decimal

    def apply(self, remaining: Decimal) -> Decimal:
        return remaining * self.percent / 100


@dataclass(frozen=True)
class FixedOff:
    amount: Decimal

    def apply(self, remaining: Decimal) -> Decimal:
        return min(self.amount, remaining)


def total_discount(subtotal: Decimal, discounts: list) -> Decimal:
    ordered = [d for d in discounts if isinstance(d, PercentOff)] + [
        d for d in discounts if isinstance(d, FixedOff)
    ]
    remaining = subtotal
    total = Decimal(0)
    for discount in ordered:
        off = discount.apply(remaining)
        total += off
        remaining -= off
    return round_cents(total)
