# invoices

Computes invoice totals with discounts and per-category tax.

## Specification

All amounts are `decimal.Decimal`. "Round" always means round half-up to cents (0.01).

1. **Subtotal** is the sum of `unit_price * qty` over all lines.
2. **Discounts** are applied to the subtotal. All `PercentOff` discounts are applied
   first (in the order given), then all `FixedOff` discounts (in the order given).
   Each discount applies to the amount remaining after the previous ones. A `FixedOff`
   never takes the remaining amount below zero. The total discount is rounded.
3. **Allocation.** The total discount is allocated across lines in proportion to each
   line's amount: each line's share is `round(discount * line_amount / subtotal)`,
   except the last line, which gets whatever is left so the shares sum exactly to the
   total discount.
4. **Tax** is computed per line on the line's discounted amount
   (`line_amount - share`), using the rate for the line's category, and each line's
   tax is rounded separately. The invoice tax is the sum of the line taxes.
5. **Total** is `subtotal - discount + tax`.

Tax rates: `standard` 20%, `reduced` 5%, `zero` 0%. An unknown category raises
`ValueError`.

`compute_totals(invoice)` returns a dict with the keys `subtotal`, `discount`, `tax`
and `total`, each a `Decimal` rounded to cents.
