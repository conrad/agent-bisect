# Discounts

`Invoice.discounts` is one list that can hold any mix of the types below.

## Line-level discounts

Line-level discounts are applied before invoice-level ones. On each line they apply in
list order, each to what the earlier ones left of the line, each rounded separately, and
a line never goes below zero.

`BuyXGetY(sku, buy, free)` applies to lines with that SKU. The units are counted in
groups of buy + free, and in every full group, free of the units cost nothing; the
discount is the rounded price of those units.

`CategoryPercent(category, percent)` takes a percentage (`Decimal("10")` is 10%) off
each line in the category, computed on what is left of the line at that point.

## Invoice-level discounts

Invoice-level discounts apply to the base. All `PercentOff(percent)` discounts come
first, then all `FixedOff(amount)` discounts, then at most one coupon; within each kind,
list order is kept, and the order of kinds does not depend on the list. Each discount
works on what the previous ones left, and a fixed amount or coupon can only take what is
left. The intermediate amounts are not rounded: the invoice discount is the base minus
the final remainder, rounded.

`Coupon(code, amount, min_spend)` is a fixed amount off, available when the base is
min_spend or more. An invoice uses one coupon at most: the largest amount among the
available coupons.

## Allocation

The invoice discount is shared across lines in proportion to net amount. A line's
share is the invoice discount times net / base, rounded, except for the last line
whose net amount is positive: it takes the remainder, so the shares sum to the invoice
discount. Lines with zero net amount, and all lines when the base is zero, get nothing.
