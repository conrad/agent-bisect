# Joins, aliases and HAVING

## Table names and aliases

Each table in `FROM` or a join is known in the query by a name: its alias when it has
one, otherwise the table name. An aliased table can only be called by its alias. Two
tables in one query may not be known by the same name (`QueryError`), so joining a table
to itself needs an alias on at least one side.

## Column references

`t.col` refers to column `col` of the table known as `t`. A name that isn't a table in
the query, or a column that table doesn't have, is a `QueryError`.

An unqualified `col` refers to the one table in the query that has a column of that
name. If none has it, or more than one has it, it is a `QueryError`; the error does not
depend on whether any rows are processed.

Both forms may be used anywhere a column may appear: in `SELECT`, `ON`, `WHERE`,
`GROUP BY`, `HAVING`, `ORDER BY` and inside aggregates. `p.price` and `price` are the
same column when they name the same column of the same table. In `ORDER BY`, an
unqualified name that is the alias of an output column means that output column, as
before; a qualified name always means a table column.

## Joins

Joins are applied left to right; each one combines the rows built so far (the left
side) with the rows of the joined table (the right side).

`JOIN` (or `INNER JOIN`) produces, for each left row in order, one combined row for each
right row, in table order, for which the `ON` condition is TRUE. Left rows with no such
right row are dropped.

`LEFT JOIN` (or `LEFT OUTER JOIN`) is the same, except that a left row with no right row
for which the condition is TRUE is kept once, in its place, with NULL in every column of
the joined table.

The `ON` condition is evaluated like `WHERE`: only TRUE counts, a value that isn't a
condition is a `QueryError`, and aggregates are not allowed. It may refer to the joined
table and the tables before it, but not to tables joined later (`QueryError`).

## HAVING

`HAVING` filters groups after grouping, keeping those for which its condition is TRUE.
It can use aggregates, including ones that don't appear in `SELECT`, and the `GROUP BY`
columns; any other column outside an aggregate is a `QueryError`, as in `SELECT`. Output
aliases are not visible in `HAVING`. A query with `HAVING` but no `GROUP BY` treats all
rows as one group, like a query with aggregates and no `GROUP BY`; if the condition is
not TRUE, the result has no rows.
