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


def skus(db, where):
    return [r[0] for r in db.query(f"SELECT sku FROM p WHERE {where}").rows]


# -- lexical


def test_doubled_quote_in_string(db):
    assert skus(db, "name = 'O''Brien Guide'") == ["C2"]


def test_string_may_contain_commas_and_keywords(db):
    assert db.query("SELECT 'x, FROM' AS s FROM p LIMIT 1").rows == [("x, FROM",)]


def test_keywords_case_insensitive_identifiers_case_sensitive(db):
    assert [r[0] for r in db.query("select sku from p where qty is null").rows] == ["A2", "B2"]
    with pytest.raises(QueryError):
        db.query("SELECT SKU FROM p")


def test_count_without_paren_is_a_column():
    d = Database()
    d.load_csv("t", "count,x\n1,a\n")
    assert d.query("SELECT count FROM t").rows == [(1,)]


@pytest.mark.parametrize("sql", [
    "SELECT sku FROM p extra junk",
    "SELECT sku FROM p WHERE 1 < 2 < 3",
    "SELECT sku FROM p WHERE name = 'open",
    "SELECT sku FROM nope",
    "SELECT sku FROM p WHERE price",
])
def test_errors_are_query_errors(db, sql):
    with pytest.raises(QueryError):
        db.query(sql)


# -- precedence and three-valued logic


def test_and_binds_tighter_than_or(db):
    assert skus(db, "category = 'books' OR category = 'tools' AND price < 5") == ["A1", "C2"]


def test_not_of_unknown_is_unknown(db):
    assert skus(db, "NOT (qty > 5)") == ["C1"]


def test_not_of_or_with_unknown(db):
    assert skus(db, "NOT (qty > 50 OR price > 100)") == ["A1", "C1", "C2"]


def test_unknown_values_in_results(db):
    r = db.query("SELECT qty > 50 OR price > 100, qty > 5 AND price > 100, NOT (qty > 1) "
                 "FROM p WHERE sku = 'A2'")
    assert r.rows == [(None, False, None)]


def test_null_never_equals_null(db):
    assert db.query("SELECT COUNT(*) FROM p WHERE qty = NULL").rows == [(0,)]
    assert skus(db, "qty IS NULL") == ["A2", "B2"]


def test_double_not_and_unary_minus(db):
    assert skus(db, "NOT NOT price > -1") == ["A1", "A2", "B1", "B2", "C1", "C2"]


# -- types and comparisons


def test_int_and_float_compare_numerically(db):
    assert skus(db, "price = 10") == ["A2"]


@pytest.mark.parametrize("cond", ["name > 3", "name = 3", "qty = 'ten'"])
def test_number_vs_text_is_an_error(db, cond):
    with pytest.raises(QueryError):
        db.query(f"SELECT sku FROM p WHERE {cond}")


def test_loading_rules():
    d = Database()
    d.load_csv("t", "a,b,c\n\n1,,1e3\n-2,,4\n\n")
    assert d.column_types("t") == {"a": ColType.INT, "b": ColType.TEXT, "c": ColType.FLOAT}
    assert d.query("SELECT * FROM t").rows == [(1, None, 1000.0), (-2, None, 4.0)]
    with pytest.raises(QueryError):
        d.load_csv("bad", "a,b\n1\n")
    with pytest.raises(QueryError):
        d.load_csv("dup", "a,a\n1,2\n")


# -- aggregates


def test_count_column_skips_nulls(db):
    assert db.query("SELECT COUNT(qty), COUNT(*) FROM p").rows == [(4, 6)]


def test_sum_of_ints_is_int_and_empty_sum_is_null(db):
    (total,), = db.query("SELECT SUM(qty) FROM p").rows
    assert total == 120 and isinstance(total, int)
    assert db.query("SELECT SUM(qty) FROM p WHERE qty IS NULL").rows == [(None,)]


def test_aggregate_without_group_by_always_returns_one_row(db):
    assert db.query("SELECT COUNT(*), SUM(qty) FROM p WHERE 1 = 2").rows == [(0, None)]


def test_min_max_on_text(db):
    assert db.query("SELECT MIN(name), MAX(name) FROM p").rows == [("Apple", "Widget")]


def test_null_forms_its_own_group(db):
    r = db.query("SELECT category, COUNT(*) FROM p GROUP BY category")
    assert r.rows == [("tools", 2), ("food", 2), (None, 1), ("books", 1)]


def test_grouping_errors(db):
    with pytest.raises(QueryError):
        db.query("SELECT name, COUNT(*) FROM p GROUP BY category")
    with pytest.raises(QueryError):
        db.query("SELECT sku FROM p WHERE COUNT(*) > 1")


# -- ordering and limits


def test_order_by_several_keys(db):
    r = db.query("SELECT category, sku FROM p WHERE category IS NOT NULL ORDER BY category, price DESC")
    assert r.rows == [("books", "C2"), ("food", "B2"), ("food", "B1"), ("tools", "A2"), ("tools", "A1")]


def test_nulls_last_ascending_first_descending(db):
    asc = [r[0] for r in db.query("SELECT sku FROM p ORDER BY qty").rows]
    desc = [r[0] for r in db.query("SELECT sku FROM p ORDER BY qty DESC").rows]
    assert asc == ["C1", "C2", "A1", "B1", "A2", "B2"]
    assert desc == ["A2", "B2", "B1", "A1", "C2", "C1"]


def test_order_by_position(db):
    assert db.query("SELECT sku, price FROM p ORDER BY 2 DESC LIMIT 1").rows == [("C1", 15.0)]
    with pytest.raises(QueryError):
        db.query("SELECT sku, price FROM p ORDER BY 3")


def test_order_by_alias_and_unselected_column(db):
    r = db.query("SELECT sku, qty AS q FROM p WHERE qty IS NOT NULL ORDER BY q")
    assert [x[0] for x in r.rows] == ["C1", "C2", "A1", "B1"]
    r = db.query("SELECT sku FROM p ORDER BY name")
    assert [x[0] for x in r.rows] == ["B1", "A2", "C1", "C2", "B2", "A1"]


def test_order_by_aggregate_in_grouped_query(db):
    r = db.query("SELECT category, SUM(price) AS total FROM p GROUP BY category ORDER BY total DESC, 1")
    assert [x[0] for x in r.rows] == [None, "tools", "books", "food"]


def test_limit_and_offset(db):
    assert [r[0] for r in db.query("SELECT sku FROM p LIMIT 2 OFFSET 1").rows] == ["A2", "B1"]
    assert db.query("SELECT sku FROM p LIMIT 0").rows == []


# -- output names


def test_output_column_names(db):
    assert db.query("SELECT sku, qty IS NULL, price AS cost FROM p LIMIT 1").columns == \
        ["sku", "column2", "cost"]
    assert db.query("SELECT sum(qty), count(*), max(name) FROM p").columns == \
        ["SUM(qty)", "COUNT(*)", "MAX(name)"]
    assert db.query("SELECT * FROM p LIMIT 1").columns == ["sku", "name", "category", "price", "qty"]
