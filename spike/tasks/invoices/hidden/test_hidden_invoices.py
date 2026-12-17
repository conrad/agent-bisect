from decimal import Decimal as D

import pytest

from invoices import (
    BuyXGetY, CategoryPercent, Coupon, FixedOff, Invoice, LineItem, PercentOff,
    compute_totals, line_breakdown, money, render,
)


def test_amount_rounds_the_product_not_the_unit_price():
    assert compute_totals(Invoice([LineItem("x", D("0.333"), 3, "zero")]))["subtotal"] == D("1.00")


def test_qty_must_be_at_least_one():
    with pytest.raises(ValueError):
        LineItem("x", D("1.00"), 0)


def test_category_percent_applies_after_earlier_line_discount():
    inv = Invoice([LineItem("pen", D("10.00"), 3, "reduced")],
                  [BuyXGetY("pen", 2, 1), CategoryPercent("reduced", D("50"))])
    assert compute_totals(inv) == {
        "subtotal": D("30.00"), "discount": D("20.00"), "shipping": D("0"),
        "tax": D("0.50"), "total": D("10.50"),
    }


def test_percent_applies_before_fixed_whatever_the_order():
    inv = Invoice([LineItem("a", D("100.00"), 1, "zero")], [FixedOff(D("10.00")), PercentOff(D("10"))])
    assert compute_totals(inv)["discount"] == D("20.00")


def test_fixed_discount_capped_at_base():
    inv = Invoice([LineItem("a", D("5.00"), 1)], [FixedOff(D("50.00"))])
    assert compute_totals(inv) == {
        "subtotal": D("5.00"), "discount": D("5.00"), "shipping": D("0"),
        "tax": D("0.00"), "total": D("0.00"),
    }


def test_coupon_minimum_is_inclusive():
    inv = Invoice([LineItem("a", D("50.00"), 1, "zero")], [Coupon("SAVE5", D("5.00"), D("50.00"))])
    assert compute_totals(inv)["discount"] == D("5.00")


def test_only_the_largest_eligible_coupon_applies():
    inv = Invoice([LineItem("a", D("100.00"), 1, "zero")], [
        Coupon("A", D("5.00"), D("10.00")),
        Coupon("B", D("8.00"), D("10.00")),
        Coupon("C", D("30.00"), D("500.00")),
    ])
    assert compute_totals(inv)["discount"] == D("8.00")


def test_remainder_goes_to_last_line_with_a_net_amount():
    lines = [LineItem(s, D("10.00"), 1) for s in "abc"] + [LineItem("d", D("10.00"), 1, "reduced")]
    inv = Invoice(lines, [CategoryPercent("reduced", D("100")), FixedOff(D("10.00"))])
    assert [r["discount"] for r in line_breakdown(inv)] == [D("3.33"), D("3.33"), D("3.34"), D("10.00")]
    assert compute_totals(inv)["tax"] == D("3.99")


def test_tax_rounded_per_line():
    inv = Invoice([LineItem("a", D("0.03"), 1), LineItem("b", D("0.03"), 1)])
    assert compute_totals(inv)["tax"] == D("0.02")
    assert [r["tax"] for r in line_breakdown(inv)] == [D("0.01"), D("0.01")]


def test_free_shipping_uses_goods_total_after_discounts():
    inv = Invoice([LineItem("a", D("60.00"), 2)], [CategoryPercent("standard", D("25"))], shipping=D("5.00"))
    assert compute_totals(inv) == {
        "subtotal": D("120.00"), "discount": D("30.00"), "shipping": D("5.00"),
        "tax": D("19.00"), "total": D("114.00"),
    }


def test_shipping_waived_at_exactly_one_hundred():
    inv = Invoice([LineItem("a", D("100.00"), 1, "zero")], shipping=D("5.00"))
    assert compute_totals(inv)["shipping"] == D("0")


def test_shipping_taxed_at_highest_line_rate():
    inv = Invoice([LineItem("a", D("20.00"), 1, "reduced"), LineItem("b", D("5.00"), 1, "zero")],
                  shipping=D("10.00"))
    assert compute_totals(inv)["tax"] == D("1.50")


def test_exempt_invoice_has_no_tax():
    inv = Invoice([LineItem("a", D("20.00"), 1)], shipping=D("10.00"), exempt=True)
    assert compute_totals(inv)["tax"] == D("0")


def test_exempt_invoice_still_rejects_unknown_category():
    with pytest.raises(ValueError):
        compute_totals(Invoice([LineItem("a", D("1.00"), 1, "luxury")], exempt=True))


def test_money_thousands_and_negatives():
    assert money(D("1234567.5")) == "1,234,567.50"
    assert money(D("-5")) == "(5.00)"
    assert money(D("0")) == "0.00"


def test_render_readme_example():
    inv = Invoice([LineItem("pen", D("2.50"), 4)], [PercentOff(D("10"))], shipping=D("4.95"))
    assert render(inv) == (
        "pen x4                     10.00\n"
        "--------------------------------\n"
        "Subtotal                   10.00\n"
        "Discount                  (1.00)\n"
        "Shipping                    4.95\n"
        "Tax                         2.79\n"
        "Total                      16.74\n"
    )


def test_render_long_labels():
    inv = Invoice([LineItem("abcdefghijklmnopqrstu", D("1.00"), 1), LineItem("abcdefghijklmnop", D("1.00"), 1)])
    first, second = render(inv).splitlines()[:2]
    assert first == "abcdefghijklmnopqr… " + "        1.00"
    assert second == "abcdefghijklmnop x1 " + "        1.00"


def test_render_waived_shipping_shows_free():
    inv = Invoice([LineItem("a", D("100.00"), 1, "zero")], shipping=D("5.00"))
    assert "Shipping                    FREE" in render(inv).splitlines()
