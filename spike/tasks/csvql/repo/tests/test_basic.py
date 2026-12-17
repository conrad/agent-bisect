import pytest

from csvql import ColType, Database, QueryError

PRODUCTS = """sku,name,category,price,qty
A1,Widget,tools,2.50,10
A2,Gadget,tools,10,
B1,Apple,food,0.5,100
B2,Pear,food,0.75,
C1,Manual,,15,3
C2,O'Brien Guide,books,12,7
"""


@pytest.fixture
def db():
    d = Database()
    d.load_csv("p", PRODUCTS)
    return d


def test_column_types(db):
    assert db.column_types("p") == {
        "sku": ColType.TEXT, "name": ColType.TEXT, "category": ColType.TEXT,
        "price": ColType.FLOAT, "qty": ColType.INT,
    }


def test_mixed_whole_and_decimal_is_float():
    d = Database()
    d.load_csv("t", "x\n1\n2.5\n")
    assert d.column_types("t") == {"x": ColType.FLOAT}
    assert d.query("SELECT x FROM t").rows == [(1.0,), (2.5,)]


def test_where(db):
    assert db.query("SELECT sku FROM p WHERE price > 5").rows == [("A2",), ("C1",), ("C2",)]


def test_order_by_desc_with_limit(db):
    assert db.query("SELECT sku FROM p ORDER BY price DESC LIMIT 2").rows == [("C1",), ("C2",)]


def test_count_star(db):
    r = db.query("SELECT COUNT(*) FROM p")
    assert r.columns == ["COUNT(*)"]
    assert r.rows == [(6,)]


def test_avg_is_a_float(db):
    (value,), = db.query("SELECT AVG(qty) FROM p WHERE qty < 50").rows
    assert value == pytest.approx(20 / 3)


def test_group_by(db):
    r = db.query("SELECT category, COUNT(*) AS n FROM p WHERE category IS NOT NULL GROUP BY category")
    assert r.columns == ["category", "n"]
    assert r.rows == [("tools", 2), ("food", 2), ("books", 1)]


def test_syntax_error(db):
    with pytest.raises(QueryError):
        db.query("SELECT FROM p")
