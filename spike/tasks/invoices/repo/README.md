# invoices

Computes invoice totals with line-level and invoice-level discounts, shipping and
per-category tax, and renders an invoice as plain text.

```python
from decimal import Decimal as D
from invoices import Invoice, LineItem, PercentOff, compute_totals, render

inv = Invoice([LineItem("pen", D("2.50"), 4)], [PercentOff(D("10"))], shipping=D("4.95"))
compute_totals(inv)  # {'subtotal': ..., 'discount': ..., 'shipping': ..., 'tax': ..., 'total': ...}
print(render(inv))
```

The specification is this file plus docs/discounts.md (discount types, their order and
allocation) and docs/output.md (the text layout). All three are equally binding.

## Money

All amounts are `decimal.Decimal`. Rounding is half-up to cents, and every amount the
library returns is rounded.

## Models

`LineItem(sku, unit_price, qty, category="standard")` describes one line. The
constructor raises `ValueError` unless qty is a positive integer and unit_price is zero
or more. The amount of a line is unit_price times qty, rounded.

`Invoice(lines, discounts=[], shipping=Decimal("0"), exempt=False)` holds the lines, a
list of discounts, the shipping charge before any waiver, and whether the customer is
tax-exempt.

## Computing totals

The subtotal is the sum of the line amounts. Line-level discounts reduce individual
lines, and what is left of a line after them is its net amount. The sum of the net
amounts is the base. Invoice-level discounts reduce the base and produce one rounded
invoice discount, which is then allocated across the lines as described in
docs/discounts.md. The goods total is the base minus the invoice discount.

Shipping is free when the goods total reaches 100.00; below that, the invoice's shipping
charge applies.

Tax is charged per line on the line's net amount less its allocated share, at the rate
for the line's category, and each line's tax is rounded on its own. Shipping is taxed
at the largest rate found among the invoice's lines (zero for an invoice with no lines),
rounded separately. The invoice tax is the line taxes plus the shipping tax, and it is
zero throughout for an exempt invoice.

The total is the subtotal, less all discounts (line-level and invoice-level), plus
shipping charged, plus tax.

The categories are standard (20%), reduced (5%) and zero (0%). compute_totals,
line_breakdown and render raise `ValueError` for a line with any other category; the
category check does not depend on the exempt flag.

## API

- `compute_totals(invoice)` returns a dict with exactly the keys `subtotal`,
  `discount`, `shipping`, `tax` and `total`, where shipping is the amount charged.
- `line_breakdown(invoice)` returns one dict per line, in order, with the keys `sku`,
  `qty`, `amount`, `discount` (all discount attributed to that line, line-level and
  allocated) and `tax` (the line's own tax).
- `render(invoice)` and `money(amount)` are described in docs/output.md.
