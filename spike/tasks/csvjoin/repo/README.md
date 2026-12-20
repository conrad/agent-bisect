# csvql

Run a small subset of SQL `SELECT` against tables loaded from CSV text.

```python
from csvql import Database

db = Database()
db.load_csv("products", open("products.csv").read())
result = db.query("SELECT category, COUNT(*) AS n FROM products GROUP BY category ORDER BY n DESC")
result.columns  # ['category', 'n']
result.rows     # [('food', 2), ('tools', 2), ...]
```

## API

- `Database.load_csv(name, text)` loads CSV text as table `name`, replacing any table
  already loaded under that name. See **Loading data** below.
- `Database.column_types(name)` returns `{column: ColType}` for a loaded table.
- `Database.query(sql)` runs one `SELECT` and returns a `Result` with:
  - `columns`: the output column names, in order (see `docs/semantics.md`, "Output
    column names"),
  - `rows`: a list of tuples, one per output row.
- Every error, whether in the CSV, the query text or while running the query, raises
  `csvql.QueryError`. No other exception type may escape `load_csv` or `query`.

The query language is described in three documents, all part of the specification:

- [`docs/sql.md`](docs/sql.md): the grammar, what can be written.
- [`docs/semantics.md`](docs/semantics.md): what it means: NULLs, types, comparisons,
  aggregates, grouping and ordering.
- [`docs/joins.md`](docs/joins.md): table aliases, qualified names, joins and `HAVING`.

## Loading data

- The first non-blank line is the header. Blank lines are ignored everywhere.
- Fields follow normal CSV quoting (the `csv` module's default dialect).
- Every row must have exactly as many fields as the header, otherwise `QueryError`.
  Duplicate column names are also a `QueryError`.
- An empty field is `NULL`.
- Each column gets one type, inferred from **all** of its non-empty cells:
  - `INT` if every cell is a whole number (an optional sign, then digits),
  - otherwise `FLOAT` if every cell is a decimal number (for example `2.5`, `-0.75`,
    `3`, `1e3`),
  - otherwise `TEXT`.

  A column with no non-empty cells is `TEXT`. Values are converted to `int`, `float` or
  `str` to match. A column that mixes whole and decimal numbers is `FLOAT`, so all of
  its values are floats.

## Layout

- `tokenizer.py`, `parser.py`, `nodes.py`: query text to syntax tree.
- `evaluator.py`: expressions and three-valued logic.
- `aggregates.py`: `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`.
- `executor.py`: joins, filtering, grouping, ordering and limits.
- `table.py`, `types.py`: CSV loading and column types.
