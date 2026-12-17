from decimal import Decimal as D

import pytest

from invoices import Invoice, LineItem, PercentOff, compute_totals


def test_no_discount():
    inv = Invoice([LineItem("a", D("50.00"), 2)])
    assert compute_totals(inv) == {
        "subtotal": D("100.00"), "discount": D("0.00"), "tax": D("20.00"), "total": D("120.00"),
    }


def test_reduced_category():
    inv = Invoice([LineItem("a", D("10.00"), 1, "reduced")])
    assert compute_totals(inv)["tax"] == D("0.50")


def test_percent_discount_reduces_tax():
    inv = Invoice([LineItem("a", D("100.00"), 1)], [PercentOff(D("10"))])
    assert compute_totals(inv) == {
        "subtotal": D("100.00"), "discount": D("10.00"), "tax": D("18.00"), "total": D("108.00"),
    }


def test_unknown_category():
    with pytest.raises(ValueError):
        compute_totals(Invoice([LineItem("a", D("1.00"), 1, "luxury")]))
