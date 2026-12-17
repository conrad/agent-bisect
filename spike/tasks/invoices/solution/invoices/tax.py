from decimal import Decimal

RATES = {
    "standard": Decimal("0.20"),
    "reduced": Decimal("0.05"),
    "zero": Decimal("0"),
}


def rate_for(category: str) -> Decimal:
    try:
        return RATES[category]
    except KeyError:
        raise ValueError(f"unknown tax category: {category}") from None


def shipping_rate(categories: list[str]) -> Decimal:
    """Shipping is taxed at the highest rate among the invoice's lines (0 with no lines)."""
    return max((rate_for(c) for c in categories), default=Decimal(0))
