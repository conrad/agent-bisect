from decimal import Decimal

from .discounts import total_discount
from .models import Invoice
from .money import round_cents
from .tax import rate_for


def compute_totals(invoice: Invoice) -> dict[str, Decimal]:
    subtotal = sum((line.amount for line in invoice.lines), Decimal(0))
    discount = total_discount(subtotal, invoice.discounts)

    shares = []
    allocated = Decimal(0)
    for i, line in enumerate(invoice.lines):
        if i == len(invoice.lines) - 1:
            share = discount - allocated
        else:
            share = round_cents(discount * line.amount / subtotal) if subtotal else Decimal(0)
        shares.append(share)
        allocated += share

    tax = sum(
        (round_cents((line.amount - share) * rate_for(line.category))
         for line, share in zip(invoice.lines, shares)),
        Decimal(0),
    )
    total = subtotal - discount + tax
    return {
        "subtotal": round_cents(subtotal),
        "discount": discount,
        "tax": round_cents(tax),
        "total": round_cents(total),
    }
