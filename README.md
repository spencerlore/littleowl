# littleowl

Data checks as plain SQL. A check is a query that should return no rows. Any row it does
return is a problem, and littleowl shows you the first few. All the checks for a database
live in one TOML file next to it.

A little owl sits and watches. This one watches a database.

## Use it

Needs Python 3.11 or newer and nothing else. From a copy of this repo:

```
pip install .
```

Or skip the install and run it from the repo folder as `python -m littleowl`.

Write a checks file:

```toml
database = "shop.db"

[[check]]
name = "totals match their lines"
sql = """
select o.id, o.total, sum(l.quantity * l.price) as lines_total
from orders o join order_lines l on l.order_id = o.id
group by o.id, o.total
having abs(o.total - sum(l.quantity * l.price)) > 0.005
"""

[[check]]
name = "order ids are unique"
unique = "orders.id"

[[check]]
name = "orders are recent"
fresh = { column = "orders.placed_on", within = "2 days" }
severity = "warn"
```

Then run it:

```
littleowl run checks.toml
```

There is a small shop database with a few faults planted in it under `examples/`:

```
$ python examples/make_shop.py
$ littleowl run examples/checks.toml --now 2026-03-09T09:00:00
ok    there are orders                      0 rows    0.3 ms
FAIL  order ids are unique                   1 row    0.1 ms
      id   times
      104  2
FAIL  orders have a customer                 1 row    0.0 ms
      id   customer_id  placed_on            total
      102  null         2026-03-03 16:05:00  7.25
ok    orders point at a real customer       0 rows    0.0 ms
FAIL  order lines point at a real order      1 row    0.1 ms
      id  order_id  item  quantity  price
      6   107       wine  2         30.5
FAIL  totals match their lines               1 row    0.1 ms
      id   total  lines_total
      101  81.0   18.0
WARN  one customer per email                 1 row    0.0 ms
      email             times
      bram@example.com  2
WARN  orders are recent                      1 row    0.1 ms
      latest               wanted_after
      2026-03-05 13:22:00  2026-03-07 09:00:00

8 checks: 2 ok, 2 warnings, 4 failed
```

The exit code is 1 if a check fails or a query breaks, and 0 otherwise, so it can sit in a
script or a scheduled job. Warnings are shown but do not fail the run. A query that breaks is
reported with the database's own message and the rest still run. A mistake in the checks file
itself stops everything before any query runs, with exit code 2.

Options for `run`:

- `--db path` check a different database from the one named in the file
- `--only text` run only the checks with this in their name
- `--sample N` how many offending rows to show per check (default 5)
- `--json` print the results as JSON instead
- `--now 2026-01-31T00:00:00` the moment `fresh` counts back from, instead of the clock

## The shorthands

Most checks are the same few questions, so there are shorthands for them. Each one is turned
into a query, and `littleowl show checks.toml` prints that query so nothing is hidden.

| Shorthand | Passes when |
| --- | --- |
| `unique = "orders.id"` | no value appears twice. A list of columns from one table checks them together. |
| `not_null = "orders.total"` | the column is never null |
| `references = { from = "order_lines.order_id", to = "orders.id" }` | every value on the left exists on the right |
| `fresh = { column = "orders.placed_on", within = "2 days" }` | the newest value is no older than that. Minutes, hours, days or weeks. |
| `rows = { table = "orders", min = 1, max = 100000 }` | the row count is in range. Either end can be left off. |

`unique` and `references` skip nulls, the way the matching constraints do. Use `not_null` for those.

## How it works

Each check becomes one query. littleowl runs it, keeps the first few rows to show you and
counts the rest without holding on to them.

Shorthand values get pasted into SQL, so they have to be plain `table.column` names (letters,
digits and underscores, with an optional schema in front). Anything else is refused, and every
part is quoted.

The database is opened read-only. A check that tries to change anything fails with an error
and changes nothing.

Files ending in `.duckdb` are opened with DuckDB, which you need to install yourself
(`pip install duckdb`). Everything else is treated as SQLite.

## Limits

- SQLite and DuckDB files only. No servers.
- `fresh` compares against this computer's local time and knows nothing about time zones. If
  the column is stored in UTC, pass `--now` in UTC.
- A raw `sql` check runs exactly as written. Only the shorthands are checked for odd input.
- The offending rows are counted by reading all of them, so a check that matches millions of
  rows takes as long as that query takes.

## Tests

```
python -m unittest discover -s tests
```

The DuckDB tests are skipped if DuckDB is not installed.
