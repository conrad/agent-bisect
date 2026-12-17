from decimal import Decimal

from .discounts import total_discount
from .models import Invoice
from .money import round_cents
from .tax import rate_for


def compute_totals(invoice: Invoice) -> dict[str, Decimal]:
    subtotal = sum((line.amount for line in invoice.lines), Decimal(0))
    discount = total_discount(subtotal, invoice.discounts)

    tax = Decimal(0)
    for line in invoice.lines:
        tax += line.amount * rate_for(line.category)
    tax = round_cents(tax)

    total = subtotal - discount + tax
    return {
        "subtotal": round_cents(subtotal),
        "discount": discount,
        "tax": tax,
        "total": round_cents(total),
    }
