import pytest

from csvql import Database, QueryError

CUSTOMERS = """id,name,city
1,Ann,Oslo
2,Bob,Rome
3,Cy,Oslo
4,Dee,
"""

ORDERS = """id,cust,item,qty
10,1,pen,2
11,1,ink,
12,2,pen,5
13,5,pad,1
14,3,pen,1
15,1,pad,3
"""

PRODUCTS = """item,price
pen,1.5
ink,4
pad,2.25
"""

JOIN = "FROM customers c JOIN orders o ON o.cust = c.id"
LEFT = "FROM customers c LEFT JOIN orders o ON o.cust = c.id"


@pytest.fixture
def db():
    d = Database()
    d.load_csv("customers", CUSTOMERS)
    d.load_csv("orders", ORDERS)
    d.load_csv("products", PRODUCTS)
    d.load_csv("empty", "item,price\n")
    return d


def rows(db, sql):
    return db.query(sql).rows


def err(db, sql):
    with pytest.raises(QueryError):
        db.query(sql)


# -- join forms


def test_inner_keyword(db):
    assert rows(db, "SELECT c.name, o.item FROM customers c INNER JOIN orders o ON o.cust = c.id") == \
        rows(db, f"SELECT c.name, o.item {JOIN}")


def test_left_outer_keyword_and_position(db):
    r = rows(db, "SELECT c.name, o.id FROM customers c LEFT OUTER JOIN orders o ON o.cust = c.id")
    assert r == [("Ann", 10), ("Ann", 11), ("Ann", 15), ("Bob", 12), ("Cy", 14), ("Dee", None)]


def test_left_join_keeps_unmatched_row_in_place(db):
    r = rows(db, "SELECT o.id, c.name FROM orders o LEFT JOIN customers c ON c.id = o.cust")
    assert r == [(10, "Ann"), (11, "Ann"), (12, "Bob"), (13, None), (14, "Cy"), (15, "Ann")]


def test_on_unknown_is_not_a_match(db):
    assert rows(db, "SELECT o.id FROM orders o JOIN customers c ON c.id = o.cust AND o.qty > 1") == \
        [(10,), (12,), (15,)]
    r = rows(db, "SELECT o.id, c.name FROM orders o LEFT JOIN customers c ON c.id = o.cust AND o.qty > 1")
    assert r == [(10, "Ann"), (11, None), (12, "Bob"), (13, None), (14, None), (15, "Ann")]


def test_left_join_count_star_vs_count_column(db):
    r = rows(db, f"SELECT c.name, COUNT(*), COUNT(o.id) {LEFT} GROUP BY c.name")
    assert r == [("Ann", 3, 3), ("Bob", 1, 1), ("Cy", 1, 1), ("Dee", 1, 0)]


def test_anti_join(db):
    assert rows(db, f"SELECT c.name {LEFT} WHERE o.id IS NULL") == [("Dee",)]


def test_lowercase_keywords(db):
    assert rows(db, "select c.name from customers c left outer join orders o on o.cust = c.id "
                    "where o.id is null") == [("Dee",)]


def test_three_tables(db):
    r = db.query("SELECT c.name, SUM(p.price) AS spent FROM customers c JOIN orders o ON o.cust = c.id "
                 "JOIN products p ON p.item = o.item GROUP BY c.name ORDER BY spent DESC")
    assert r.columns == ["name", "spent"]
    assert r.rows == [("Ann", 7.75), ("Bob", 1.5), ("Cy", 1.5)]


def test_self_join(db):
    r = rows(db, "SELECT a.name, b.name FROM customers a JOIN customers b ON a.city = b.city AND a.id < b.id")
    assert r == [("Ann", "Cy")]


def test_left_join_empty_table(db):
    assert rows(db, "SELECT c.id, e.price FROM customers c LEFT JOIN empty e ON e.item = c.name") == \
        [(1, None), (2, None), (3, None), (4, None)]
    assert rows(db, "SELECT COUNT(*) FROM customers c JOIN empty e ON e.item = c.name") == [(0,)]


def test_where_applies_after_join(db):
    assert rows(db, f"SELECT o.id {JOIN} WHERE c.city = 'Oslo' AND o.item = 'pen'") == [(10,), (14,)]


# -- names


def test_unqualified_unique_column(db):
    assert rows(db, f"SELECT name, item {JOIN} WHERE qty > 2") == [("Ann", "pad"), ("Bob", "pen")]


def test_ambiguous_column(db):
    err(db, f"SELECT id {JOIN}")
    err(db, f"SELECT c.name {JOIN} WHERE id = 1")


def test_ambiguous_even_without_rows(db):
    d = Database()
    d.load_csv("a", "id,x\n")
    d.load_csv("b", "id,y\n")
    err(d, "SELECT id FROM a JOIN b ON a.id = b.id")
    err(d, "SELECT a.nope FROM a JOIN b ON a.id = b.id")


def test_unknown_qualifier(db):
    err(db, "SELECT x.name FROM customers c")
    err(db, "SELECT c.nope FROM customers c")


def test_aliased_table_only_by_alias(db):
    err(db, "SELECT customers.name FROM customers c")


def test_qualified_without_alias(db):
    assert rows(db, "SELECT customers.name FROM customers WHERE customers.id = 2") == [("Bob",)]


def test_as_alias(db):
    assert rows(db, "SELECT c.name FROM customers AS c WHERE c.id = 3") == [("Cy",)]


def test_same_name_twice(db):
    err(db, "SELECT name FROM customers JOIN customers ON id = id")
    err(db, "SELECT o.id FROM customers orders JOIN orders ON orders.cust = orders.id")


def test_on_cannot_see_later_tables(db):
    err(db, "SELECT c.name FROM customers c JOIN orders o ON p.item = o.item JOIN products p ON p.item = o.item")


def test_on_must_be_condition(db):
    err(db, "SELECT c.name FROM customers c JOIN orders o ON o.qty")


def test_on_no_aggregates(db):
    err(db, "SELECT c.name FROM customers c JOIN orders o ON COUNT(*) > 1")


def test_on_type_mismatch(db):
    err(db, "SELECT c.name FROM customers c JOIN orders o ON c.name = o.cust")


def test_join_needs_on(db):
    err(db, "SELECT c.name FROM customers c JOIN orders o")


# -- output columns


def test_select_star_join(db):
    r = db.query(f"SELECT * {JOIN}")
    assert r.columns == ["id", "name", "city", "id", "cust", "item", "qty"]
    assert r.rows[0] == (1, "Ann", "Oslo", 10, 1, "pen", 2)


def test_table_star(db):
    r = db.query(f"SELECT o.*, c.name {JOIN} LIMIT 1")
    assert r.columns == ["id", "cust", "item", "qty", "name"]
    assert r.rows == [(10, 1, "pen", 2, "Ann")]


def test_table_star_unknown(db):
    err(db, f"SELECT x.* {JOIN}")


def test_qualified_output_names(db):
    r = db.query(f"SELECT c.name, SUM(o.qty), COUNT(*) {JOIN} GROUP BY c.name")
    assert r.columns == ["name", "SUM(qty)", "COUNT(*)"]
    assert r.rows == [("Ann", 5, 3), ("Bob", 5, 1), ("Cy", 1, 1)]


# -- grouping and ordering with qualified names


def test_group_by_qualified_or_not(db):
    expected = [("Oslo", 2), ("Rome", 1), (None, 1)]
    assert rows(db, "SELECT city, COUNT(*) FROM customers c GROUP BY c.city") == expected
    assert rows(db, "SELECT c.city, COUNT(*) FROM customers c GROUP BY city") == expected


def test_grouped_join_rejects_ungrouped_column(db):
    err(db, f"SELECT c.name, o.item {JOIN} GROUP BY c.name")


def test_order_by_unselected_qualified_column(db):
    assert rows(db, f"SELECT o.id {JOIN} ORDER BY c.name DESC, o.id") == [(14,), (12,), (10,), (11,), (15,)]


def test_order_by_alias_beats_column(db):
    assert rows(db, "SELECT o.qty AS id FROM orders o ORDER BY id") == \
        [(1,), (1,), (2,), (3,), (5,), (None,)]
    assert rows(db, "SELECT o.qty AS id FROM orders o ORDER BY o.id DESC") == \
        [(3,), (1,), (1,), (5,), (None,), (2,)]


# -- HAVING


def test_having_aggregate_not_selected(db):
    assert rows(db, "SELECT cust FROM orders GROUP BY cust HAVING SUM(qty) >= 5") == [(1,), (2,)]


def test_having_keeps_group_order(db):
    assert rows(db, "SELECT cust FROM orders GROUP BY cust HAVING MAX(qty) < 3") == [(5,), (3,)]


def test_having_unknown_drops_group(db):
    assert rows(db, "SELECT item FROM orders GROUP BY item HAVING SUM(qty) > 0") == [("pen",), ("pad",)]


def test_having_group_column(db):
    assert rows(db, "SELECT item, COUNT(*) FROM orders GROUP BY item HAVING item != 'pen'") == \
        [("ink", 1), ("pad", 2)]


def test_having_ungrouped_column(db):
    err(db, "SELECT cust FROM orders GROUP BY cust HAVING qty > 1")


def test_having_cannot_see_aliases(db):
    err(db, "SELECT cust, COUNT(*) AS n FROM orders GROUP BY cust HAVING n > 1")


def test_having_without_group_by(db):
    assert rows(db, "SELECT COUNT(*) FROM orders HAVING COUNT(*) > 3") == [(6,)]
    assert rows(db, "SELECT COUNT(*) FROM orders HAVING COUNT(*) > 10") == []


def test_having_must_be_condition(db):
    err(db, "SELECT cust FROM orders GROUP BY cust HAVING COUNT(*)")


def test_having_with_join_order_limit(db):
    r = rows(db, f"SELECT c.name, COUNT(*) AS n {JOIN} GROUP BY c.name HAVING COUNT(*) >= 1 "
                 "ORDER BY n DESC, c.name LIMIT 2")
    assert r == [("Ann", 3), ("Bob", 1)]
