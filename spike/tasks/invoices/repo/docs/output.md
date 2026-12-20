# Output

## money(amount)

Returns the amount with two decimal places and comma thousands separators. Negative
amounts are written in parentheses without a minus sign.

## render(invoice)

Each row has a 20-character left-aligned label column and a 12-character right-aligned
value column. Labels too long to leave a space before the value column are shortened to
18 characters plus `…` (U+2026).

Rows, in order: one per line item (label `<sku> x<qty>`, value the line's amount before
discounts); a row of 32 hyphens; Subtotal; Discount (the total discount as a negative
amount, omitted when there is no discount); Shipping (FREE when waived; the row is
omitted when the invoice has no shipping charge); Tax; Total. Rows are joined with
newlines and the output ends with one newline.

Example: one line `LineItem("pen", Decimal("2.50"), 4)`, `PercentOff(10)`, shipping 4.95:

```
pen x4                     10.00
--------------------------------
Subtotal                   10.00
Discount                  (1.00)
Shipping                    4.95
Tax                         2.79
Total                      16.74
```
