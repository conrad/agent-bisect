from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class LineItem:
    sku: str
    unit_price: Decimal
    qty: int
    category: str = "standard"

    @property
    def amount(self) -> Decimal:
        return self.unit_price * self.qty


@dataclass
class Invoice:
    lines: list[LineItem]
    discounts: list = field(default_factory=list)
