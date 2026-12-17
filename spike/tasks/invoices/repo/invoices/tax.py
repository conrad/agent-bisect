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
