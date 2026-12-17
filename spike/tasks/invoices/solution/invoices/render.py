"""Plain-text invoice rendering. The layout is specified in docs/output.md."""

from decimal import Decimal

from .models import Invoice
from .totals import breakdown

LEFT = 20
RIGHT = 12


def money(amount: Decimal) -> str:
    text = f"{abs(amount):,.2f}"
    return f"({text})" if amount < 0 else text


def _row(left: str, right: str) -> str:
    return f"{left:<{LEFT}}{right:>{RIGHT}}"


def _label(sku: str, qty: int) -> str:
    label = f"{sku} x{qty}"
    if len(label) > LEFT - 1:
        label = label[:LEFT - 2] + "…"
    return label


def render(invoice: Invoice) -> str:
    b = breakdown(invoice)
    out = [_row(_label(r["sku"], r["qty"]), money(r["amount"])) for r in b["lines"]]
    out.append("-" * (LEFT + RIGHT))
    out.append(_row("Subtotal", money(b["subtotal"])))
    if b["discount"]:
        out.append(_row("Discount", money(-b["discount"])))
    if invoice.shipping:
        out.append(_row("Shipping", "FREE" if b["shipping_waived"] else money(b["shipping"])))
    out.append(_row("Tax", money(b["tax"])))
    out.append(_row("Total", money(b["total"])))
    return "\n".join(out) + "\n"
