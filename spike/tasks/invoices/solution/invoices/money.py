from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def round_cents(amount: Decimal) -> Decimal:
    """Round half-up to cents. See README.md, "Money"."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)
