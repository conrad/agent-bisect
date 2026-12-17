from decimal import Decimal

from .discounts import invoice_discount, line_discounts
from .models import Invoice
from .money import round_cents
from .tax import rate_for, shipping_rate

FREE_SHIPPING_THRESHOLD = Decimal("100.00")


def allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split `total` across lines in proportion to `weights` (docs/discounts.md, "Allocation")."""
    base = sum(weights, Decimal(0))
    shares = [Decimal(0)] * len(weights)
    if base == 0:
        return shares
    last = max(i for i, w in enumerate(weights) if w > 0)
    for i, w in enumerate(weights):
        if i != last:
            shares[i] = round_cents(total * w / base)
    shares[last] = total - sum(shares, Decimal(0))
    return shares


def breakdown(invoice: Invoice) -> dict:
    lines = invoice.lines
    for line in lines:
        rate_for(line.category)  # unknown categories are rejected, even on exempt invoices

    amounts = [line.amount for line in lines]
    line_offs = line_discounts(lines, invoice.discounts)
    nets = [a - d for a, d in zip(amounts, line_offs)]
    base = sum(nets, Decimal(0))
    inv_off = invoice_discount(base, invoice.discounts)
    shares = allocate(inv_off, nets)
    goods = base - inv_off

    shipping = invoice.shipping
    waived = bool(shipping) and goods >= FREE_SHIPPING_THRESHOLD
    if waived:
        shipping = Decimal(0)

    rows = []
    for line, amount, line_off, net, share in zip(lines, amounts, line_offs, nets, shares):
        taxable = net - share
        tax = Decimal(0) if invoice.exempt else round_cents(taxable * rate_for(line.category))
        rows.append({"sku": line.sku, "qty": line.qty, "amount": amount,
                     "discount": line_off + share, "tax": tax})

    ship_tax = Decimal(0)
    if not invoice.exempt:
        ship_tax = round_cents(shipping * shipping_rate([line.category for line in lines]))

    subtotal = sum(amounts, Decimal(0))
    discount = sum(line_offs, Decimal(0)) + inv_off
    tax = round_cents(sum((r["tax"] for r in rows), Decimal(0)) + ship_tax)
    return {
        "lines": rows,
        "subtotal": subtotal,
        "discount": discount,
        "shipping": shipping,
        "shipping_waived": waived,
        "tax": tax,
        "total": subtotal - discount + shipping + tax,
    }


def compute_totals(invoice: Invoice) -> dict[str, Decimal]:
    b = breakdown(invoice)
    return {k: b[k] for k in ("subtotal", "discount", "shipping", "tax", "total")}


def line_breakdown(invoice: Invoice) -> list[dict]:
    return breakdown(invoice)["lines"]
