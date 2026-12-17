# Discounts

`Invoice.discounts` is one list that can hold any mix of the types below.

## Line-level discounts

These apply to individual lines, **before** any invoice-level discount. For each line,
the line-level discounts apply in the order they appear in the list, and each one
applies to what is left of the line's amount after the earlier ones. Each line-level
discount is rounded separately, and none can take a line below zero.

- `BuyXGetY(sku, buy, free)`: on each line whose SKU is `sku`, for every **complete
  group of `buy + free` units**, `free` units cost nothing. The discount is
  `round(groups * free * unit_price)`. For example, buy 2 get 1 free on 7 units is 2
  complete groups of 3, so 2 units are free.
- `CategoryPercent(category, percent)`: `percent` off each line in `category`,
  applied to what remains of the line after the earlier line-level discounts.
  `Decimal("10")` means 10%.

## Invoice-level discounts

These apply to the **base** (the sum of the lines' net amounts). They always apply in
this order, whatever order they are listed in:

1. every `PercentOff(percent)`, in list order,
2. then every `FixedOff(amount)`, in list order,
3. then at most one `Coupon`.

Each applies to the amount left after the previous ones. A `FixedOff` or `Coupon`
never takes the remaining amount below zero; it takes only what is left. The invoice
discount is `base` minus what is left at the end, **rounded once** at the end (the
intermediate amounts are not rounded).

### Coupons

`Coupon(code, amount, min_spend)` is a fixed amount off that applies only if the base
(before any invoice-level discount) is **at least** `min_spend`. Only one coupon can
apply per invoice: of the coupons whose minimum is met, the one with the largest
`amount` is used and the others are ignored.

## Allocation

The invoice discount is split across lines in proportion to their net amounts:

- Each line's share is `round(invoice_discount * net / base)`,
- except the **last line with a net amount above zero**, which gets whatever is left
  so that the shares add up exactly to the invoice discount.
- Lines whose net amount is zero get a share of zero.
- If the base is zero, every share is zero.

Line taxes are computed from what remains of each line after its share.
