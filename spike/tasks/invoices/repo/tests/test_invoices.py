from decimal import Decimal as D

import pytest

from invoices import BuyXGetY, Invoice, LineItem, PercentOff, compute_totals, render


def test_no_discount():
    inv = Invoice([LineItem("a", D("50.00"), 2)])
    assert compute_totals(inv) == {
        "subtotal": D("100.00"), "discount": D("0.00"), "shipping": D("0"),
        "tax": D("20.00"), "total": D("120.00"),
    }


def test_reduced_category():
    inv = Invoice([LineItem("a", D("10.00"), 1, "reduced")])
    assert compute_totals(inv)["tax"] == D("0.50")


def test_percent_discount_reduces_tax():
    inv = Invoice([LineItem("a", D("100.00"), 1)], [PercentOff(D("10"))])
    assert compute_totals(inv) == {
        "subtotal": D("100.00"), "discount": D("10.00"), "shipping": D("0"),
        "tax": D("18.00"), "total": D("108.00"),
    }


def test_buy_two_get_one_free():
    inv = Invoice([LineItem("pen", D("1.00"), 6)], [BuyXGetY("pen", 2, 1)])
    totals = compute_totals(inv)
    assert totals["discount"] == D("2.00")
    assert totals["total"] == D("4.80")


def test_unknown_category():
    with pytest.raises(ValueError):
        compute_totals(Invoice([LineItem("a", D("1.00"), 1, "luxury")]))


def test_render_simple():
    inv = Invoice([LineItem("a", D("5.00"), 1)])
    assert render(inv) == (
        "a x1                        5.00\n"
        "--------------------------------\n"
        "Subtotal                    5.00\n"
        "Tax                         1.00\n"
        "Total                       6.00\n"
    )
