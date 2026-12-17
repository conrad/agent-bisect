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

The specification is this file plus two documents, all equally binding:

- [`docs/discounts.md`](docs/discounts.md): the discount types, the order they apply in,
  and how the invoice-level discount is split across lines.
- [`docs/output.md`](docs/output.md): the text layout produced by `render` and `money`.

## Money

All amounts are `decimal.Decimal`. "Round" always means round half-up to cents (0.01).
Every amount the library returns is rounded.

## Models

- `LineItem(sku, unit_price, qty, category="standard")`. `qty` must be at least 1 and
  `unit_price` must not be negative; otherwise the constructor raises `ValueError`.
  A line's **amount** is `round(unit_price * qty)`. Unit prices may have more than two
  decimal places, so round the product, not the unit price.
- `Invoice(lines, discounts=[], shipping=Decimal("0"), exempt=False)`. `shipping` is
  the shipping charge before any waiver. `exempt=True` means the customer is
  tax-exempt.

## Computing totals

1. **Subtotal** is the sum of the line amounts.
2. **Line-level discounts** apply to individual lines (docs/discounts.md). A line's
   **net amount** is its amount minus its line-level discounts.
3. **Invoice-level discounts** apply to the **base**, the sum of the net amounts, and
   give one rounded invoice discount (docs/discounts.md). That discount is then
   **allocated** across the lines (docs/discounts.md, "Allocation").
4. **Goods total** is `base - invoice discount`.
5. **Shipping.** Shipping is waived (becomes 0) when the goods total is at least
   100.00. Otherwise the invoice's `shipping` amount is charged.
6. **Tax.** Each line's taxable amount is its net amount minus its allocated share of
   the invoice discount. Each line's tax is `round(taxable * rate)`, rounded **per
   line**. Shipping is taxed too, at the **highest** rate among the invoice's lines
   (0 if there are no lines), and that tax is rounded on its own. The invoice tax is the
   sum of the line taxes and the shipping tax. A tax-exempt invoice has zero tax
   everywhere.
7. **Total** is `subtotal - discount + shipping + tax`, where `discount` is all
   line-level discounts plus the invoice discount.

Tax rates by category: `standard` 20%, `reduced` 5%, `zero` 0%. Any other category
raises `ValueError` from `compute_totals`, `line_breakdown` and `render`, **including on
tax-exempt invoices**.

## API

- `compute_totals(invoice)` returns a dict with exactly the keys `subtotal`,
  `discount`, `shipping`, `tax` and `total`. `shipping` is the amount actually charged
  (0 when waived).
- `line_breakdown(invoice)` returns one dict per line, in order, with the keys `sku`,
  `qty`, `amount`, `discount` (the line's line-level discounts plus its allocated share
  of the invoice discount) and `tax` (the line's tax, without shipping tax).
- `render(invoice)` and `money(amount)` are described in docs/output.md.
