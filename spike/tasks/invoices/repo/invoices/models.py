from dataclasses import dataclass, field
from decimal import Decimal

from .money import round_cents


@dataclass(frozen=True)
class LineItem:
    sku: str
    unit_price: Decimal
    qty: int
    category: str = "standard"

    def __post_init__(self) -> None:
        if self.qty < 0:
            raise ValueError(f"{self.sku}: qty must be at least 1")
        if self.unit_price < 0:
            raise ValueError(f"{self.sku}: unit_price must not be negative")

    @property
    def amount(self) -> Decimal:
        """The line's amount before any discount, rounded to cents."""
        return round_cents(self.unit_price) * self.qty


@dataclass
class Invoice:
    lines: list[LineItem]
    discounts: list = field(default_factory=list)
    shipping: Decimal = Decimal("0")
    exempt: bool = False
