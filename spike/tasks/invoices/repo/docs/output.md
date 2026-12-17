# Output

## `money(amount) -> str`

Formats an amount with two decimals and a comma between each group of three digits:
`money(Decimal("1234.5"))` is `"1,234.50"`. A negative amount is shown in parentheses
with no minus sign: `money(Decimal("-1234.5"))` is `"(1,234.50)"`.

## `render(invoice) -> str`

Every row is a left column exactly 20 characters wide (left-aligned, padded with
spaces) followed by a right column exactly 12 characters wide (right-aligned). The
rows are, in order:

1. One row per line item. Left: `"<sku> x<qty>"`. Right: `money(amount)`, the line's
   amount before discounts. The left text must leave at least one space before the
   right column, so it is at most 19 characters: a longer label is cut to its first 18
   characters followed by `…` (a single character, U+2026).
2. A separator row of 32 `-` characters.
3. `Subtotal`, with the subtotal.
4. `Discount`, with `money` of the **negated** total discount (so it shows in
   parentheses). This row is left out when the discount is zero.
5. `Shipping`, with `money(shipping)`, or the text `FREE` when shipping was waived. This
   row is left out only when the invoice's `shipping` is zero.
6. `Tax`, with the tax.
7. `Total`, with the total.

Rows are joined with `\n`, and the result ends with a single `\n`.

Example, for one line `LineItem("pen", Decimal("2.50"), 4)` with `PercentOff(10)` and
shipping 4.95:

```
pen x4                     10.00
--------------------------------
Subtotal                   10.00
Discount                  (1.00)
Shipping                    4.95
Tax                         2.79
Total                      16.74
```
