from decimal import Decimal as D

from invoices import FixedOff, Invoice, LineItem, PercentOff, compute_totals


def test_mixed_categories_with_discount():
    inv = Invoice(
        [LineItem("a", D("60.00"), 1, "standard"), LineItem("b", D("40.00"), 1, "reduced")],
        [FixedOff(D("10.00"))],
    )
    assert compute_totals(inv) == {
        "subtotal": D("100.00"), "discount": D("10.00"), "tax": D("12.60"), "total": D("102.60"),
    }


def test_tax_rounded_per_line():
    inv = Invoice([LineItem("a", D("0.03"), 1), LineItem("b", D("0.03"), 1)])
    assert compute_totals(inv)["tax"] == D("0.02")


def test_percent_applies_before_fixed():
    inv = Invoice([LineItem("a", D("100.00"), 1, "zero")], [FixedOff(D("10.00")), PercentOff(D("10"))])
    assert compute_totals(inv)["discount"] == D("20.00")


def test_last_line_gets_allocation_remainder():
    lines = [LineItem(s, D("10.00"), 1) for s in "abc"]
    inv = Invoice(lines, [FixedOff(D("10.00"))])
    assert compute_totals(inv) == {
        "subtotal": D("30.00"), "discount": D("10.00"), "tax": D("3.99"), "total": D("23.99"),
    }


def test_fixed_discount_capped_at_subtotal():
    inv = Invoice([LineItem("a", D("5.00"), 1)], [FixedOff(D("50.00"))])
    assert compute_totals(inv) == {
        "subtotal": D("5.00"), "discount": D("5.00"), "tax": D("0.00"), "total": D("0.00"),
    }
