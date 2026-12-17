"""Discount types and how they combine. The rules are in docs/discounts.md."""

from dataclasses import dataclass
from decimal import Decimal

from .models import LineItem
from .money import round_cents

# ------------------------------------------------------------ line-level discounts


@dataclass(frozen=True)
class BuyXGetY:
    """For every complete group of `buy + free` units of `sku` on a line, `free` units are free."""

    sku: str
    buy: int
    free: int

    def line_discount(self, line: LineItem, remaining: Decimal) -> Decimal:
        if line.sku != self.sku:
            return Decimal(0)
        groups = line.qty // (self.buy + self.free)
        return min(remaining, round_cents(groups * self.free * line.unit_price))


@dataclass(frozen=True)
class CategoryPercent:
    """`percent` off every line in `category`."""

    category: str
    percent: Decimal

    def line_discount(self, line: LineItem, remaining: Decimal) -> Decimal:
        if line.category != self.category:
            return Decimal(0)
        return round_cents(remaining * self.percent / 100)


LINE_LEVEL = (BuyXGetY, CategoryPercent)

# --------------------------------------------------------- invoice-level discounts


@dataclass(frozen=True)
class PercentOff:
    percent: Decimal  # Decimal("10") means 10%


@dataclass(frozen=True)
class FixedOff:
    amount: Decimal


@dataclass(frozen=True)
class Coupon:
    code: str
    amount: Decimal
    min_spend: Decimal


def line_discounts(lines: list[LineItem], discounts: list) -> list[Decimal]:
    """Each line's total line-level discount, applying the discounts in the order given."""
    out = []
    for line in lines:
        remaining = line.amount
        for d in discounts:
            if isinstance(d, LINE_LEVEL):
                remaining -= d.line_discount(line, remaining)
        out.append(line.amount - remaining)
    return out


def invoice_discount(base: Decimal, discounts: list) -> Decimal:
    """The total invoice-level discount on `base` (the line amounts after line-level discounts)."""
    ordered: list = [d for d in discounts if isinstance(d, PercentOff)]
    ordered += [d for d in discounts if isinstance(d, FixedOff)]
    coupons = [d for d in discounts if isinstance(d, Coupon) and base >= d.min_spend]
    if coupons:
        ordered.append(FixedOff(max(c.amount for c in coupons)))
    remaining = base
    for d in ordered:
        if isinstance(d, PercentOff):
            remaining -= remaining * d.percent / 100
        else:
            remaining -= min(d.amount, remaining)
    return round_cents(base - remaining)
