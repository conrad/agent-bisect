# Query semantics

## Order of evaluation

1. `FROM` and joins: the rows of the first table, in file order, combined with each
   joined table in turn (docs/joins.md).
2. `WHERE`: keep the rows for which the condition is TRUE (not FALSE, not UNKNOWN).
3. `GROUP BY` and aggregates (see below).
4. `HAVING`: keep the groups for which the condition is TRUE.
5. `SELECT`: compute the output columns.
6. `ORDER BY`.
7. `OFFSET` then `LIMIT`: skip `OFFSET` rows (default 0), then keep at most `LIMIT`
   rows. `LIMIT 2 OFFSET 3` returns the 4th and 5th rows of the ordered result.

## NULL and three-valued logic

Conditions have three possible values: TRUE, FALSE and UNKNOWN. In results,
UNKNOWN is shown as `None`, the same as NULL.

- Any comparison (`=`, `!=`, `<`, ...) with a NULL operand is UNKNOWN. That includes
  `NULL = NULL`.
- `x IS NULL` and `x IS NOT NULL` are always TRUE or FALSE, never UNKNOWN.
- `NOT`: TRUE → FALSE, FALSE → TRUE, **UNKNOWN → UNKNOWN**.
- `AND`: FALSE if either side is FALSE; otherwise UNKNOWN if either side is UNKNOWN;
  otherwise TRUE.
- `OR`: TRUE if either side is TRUE; otherwise UNKNOWN if either side is UNKNOWN;
  otherwise FALSE.
- Unary minus of NULL is NULL.

For example, with `qty` NULL, `qty > 5` is UNKNOWN and `NOT (qty > 5)` is also
UNKNOWN, so `WHERE NOT (qty > 5)` does **not** return that row.

`AND`, `OR`, `NOT` and `WHERE` need conditions: using a number or text where a
condition is expected (for example `WHERE price`) is a `QueryError`.

## Types and comparisons

- Numbers (`INT` and `FLOAT` values, and number literals) compare numerically with each
  other: `2 = 2.0` is TRUE.
- Text compares with text, by Unicode code point, case-sensitively: `'B' < 'a'`.
- Comparing a number with text, or a condition with anything, is a `QueryError`. It is
  not FALSE.

## Aggregates and GROUP BY

- `COUNT(*)` counts rows. `COUNT(expr)` counts rows where `expr` is not NULL.
- `SUM`, `AVG`, `MIN` and `MAX` ignore NULLs. Over no non-NULL values they return NULL.
- `SUM` and `AVG` need numbers, otherwise `QueryError`. `SUM` of whole numbers is a
  whole number. `AVG` is always a float: the `AVG` of `1` and `2` is `1.5`.
- `MIN` and `MAX` work on numbers or on text.
- With `GROUP BY`, rows with equal values in every grouping column form one group, and
  the output has one row per group. **NULLs are equal to each other for grouping**: all
  rows with NULL in a grouping column (and equal values in the others) form one group.
- Groups are output in the order in which their first row appears.
- A query with aggregates but no `GROUP BY` treats all the rows that passed `WHERE` as
  one group, and always returns exactly one row, even when no rows passed. For example,
  `SELECT COUNT(*), SUM(qty) FROM t WHERE 1 = 2` returns `[(0, None)]`.
- In a grouped query, every column used in `SELECT` or `ORDER BY` outside an aggregate
  must be a `GROUP BY` column, otherwise `QueryError`.
- Aggregates are not allowed in `WHERE` (`QueryError`).

## ORDER BY

- Each `ORDER BY` item can be:
  - a whole number literal `n`: the n-th output column, counting from 1. A number
    outside `1..` the number of output columns is a `QueryError`.
  - the alias of an output column,
  - any other expression, evaluated on the row (or, in a grouped query, the group).
    In a query without grouping, this can be a column that isn't selected.
- The first item is the main sort key; later items only break ties.
- `ASC` (the default) sorts ascending, `DESC` descending.
- NULL sorts as if it were larger than every value: **last** in `ASC`, **first** in
  `DESC`.
- Sorting is stable: rows that tie on every key keep their order from before sorting.
- Without `ORDER BY`, rows come out in table order (or group order, see above).

## Output column names

`Result.columns` names each output column:

- its alias, if it has one;
- otherwise, for a column reference, the column's name without any qualifier;
- otherwise, for `COUNT(*)`, the text `COUNT(*)`;
- otherwise, for an aggregate of a column reference, the function name in upper case and
  the column name without any qualifier, for example `SUM(price)` (even if the query
  wrote `sum(p.price)`);
- otherwise `column` followed by its position, counting from 1: `column3`.

`SELECT *` returns every column of every table in the query, table by table in the order
they appear in `FROM` and the joins, each table's columns in header order, named as in
the header. `t.*` does the same for table `t` alone. Output names may repeat.
