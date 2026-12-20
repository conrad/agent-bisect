# Query grammar

```
query      := SELECT select_list FROM table_ref {join}
              [WHERE expr]
              [GROUP BY column_ref {, column_ref}]
              [HAVING expr]
              [ORDER BY order_item {, order_item}]
              [LIMIT count [OFFSET count]]
select_list:= '*' | select_item {, select_item}
select_item:= expr [AS alias] | name '.' '*'
table_ref  := name [[AS] alias]
join       := [INNER] JOIN table_ref ON expr
            | LEFT [OUTER] JOIN table_ref ON expr
column_ref := [name '.'] name
order_item := expr [ASC | DESC]
count      := whole number literal
```

## Lexical rules

- Keywords are case-insensitive: `select`, `SELECT` and `Select` are the same. The
  keywords are `SELECT FROM WHERE GROUP BY HAVING ORDER ASC DESC LIMIT OFFSET AND OR
  NOT IS NULL AS JOIN INNER LEFT OUTER ON`.
- Table names, column names and aliases are identifiers: a letter or `_`, then letters,
  digits or `_`. They are **case-sensitive** and must match the CSV header exactly.
- Numbers: digits, optionally followed by `.` and more digits (`42`, `2.50`). A number
  without a `.` is a whole number. There are no negative literals: `-5` is unary minus
  applied to `5`.
- Strings are in single quotes. A single quote inside a string is written twice:
  `'O''Brien'` is the string `O'Brien`.
  Strings may contain any other character, including spaces, commas and keywords.
- `NULL` is the null literal.
- `<>` is another way to write `!=`.

## Expressions

From lowest to highest precedence:

| Level | Operators | Notes |
|---|---|---|
| 1 | `OR` | left-associative |
| 2 | `AND` | left-associative |
| 3 | `NOT` | prefix, can repeat: `NOT NOT x` |
| 4 | `=  !=  <>  <  <=  >  >=`, `IS NULL`, `IS NOT NULL` | not chainable: `a < b < c` is an error |
| 5 | unary `-` | |
| 6 | literals, column references (`col` or `t.col`), aggregate calls, `( expr )` | |

So `a OR b AND c` means `a OR (b AND c)`, and `NOT a = 1` means `NOT (a = 1)`.

There is no arithmetic other than unary minus.

Aggregate calls: `COUNT(*)`, `COUNT(expr)`, `SUM(expr)`, `AVG(expr)`, `MIN(expr)`,
`MAX(expr)`. The function name is case-insensitive. An identifier such as `count` that
is **not** followed by `(` is an ordinary column name.

Anything that doesn't match the grammar is a `QueryError`, including trailing tokens
after a complete query.
