import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from sql_data_checks.__main__ import main
from sql_data_checks.checks import Check, ConfigError, compile_sql, load
from sql_data_checks.runner import connect, run

SHOP = """
create table customers (id integer primary key, name text);
create table orders (id integer, customer_id integer, placed_on text, total real);
insert into customers values (1, 'Ada'), (2, 'Bram');
insert into orders values
  (10, 1, '2026-01-28 10:00:00', 5.0),
  (11, 2, '2026-01-29T18:30:00', 7.5),
  (11, 2, '2026-01-29T18:30:00', 7.5),
  (12, null, '2026-01-30 08:00:00', null),
  (13, 7, '2026-01-30 09:00:00', 1.0);
"""
NOW = datetime(2026, 1, 31)


def call(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


class Shop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db = self.dir / "shop.db"
        con = sqlite3.connect(self.db)
        con.executescript(SHOP)
        con.close()

    def one(self, kind, arg, severity="error", now=NOW):
        return run(self.db, [Check("c", kind, arg, severity)], now=now)[0]

    def write(self, body, database='database = "shop.db"\n'):
        path = self.dir / "checks.toml"
        path.write_text(database + body)
        return path


class Shorthand(Shop):
    def test_sql(self):
        r = self.one("sql", "select id from orders where total > 100;")
        self.assertEqual((r.status, r.rows), ("ok", 0))
        r = self.one("sql", "select id, total from orders where total < 2")
        self.assertEqual((r.status, r.rows, r.columns, r.sample), ("fail", 1, ["id", "total"], [[13, 1.0]]))

    def test_unique(self):
        r = self.one("unique", "orders.id")
        self.assertEqual((r.status, r.sample), ("fail", [[11, 2]]))
        self.assertEqual(self.one("unique", "customers.id").status, "ok")

    def test_unique_on_several_columns(self):
        r = self.one("unique", ["orders.customer_id", "orders.placed_on"])
        self.assertEqual(r.sample, [[2, "2026-01-29T18:30:00", 2]])
        self.assertEqual(self.one("unique", ["customers.id", "customers.name"]).status, "ok")
        with self.assertRaises(ConfigError):
            self.one("unique", ["orders.id", "customers.id"])

    def test_unique_leaves_nulls_alone(self):
        con = sqlite3.connect(self.db)
        con.execute("insert into orders values (14, null, '2026-01-30 10:00:00', 2.0)")
        con.commit()
        con.close()
        self.assertEqual(self.one("unique", "orders.customer_id").sample, [[2, 2]])

    def test_not_null(self):
        r = self.one("not_null", "orders.total")
        self.assertEqual((r.status, r.rows, r.sample[0][0]), ("fail", 1, 12))
        self.assertEqual(self.one("not_null", "orders.id").status, "ok")

    def test_references(self):
        r = self.one("references", {"from": "orders.customer_id", "to": "customers.id"})
        self.assertEqual((r.rows, r.sample[0][:2]), (1, [13, 7]))   # the null customer is not_null's job
        con = sqlite3.connect(self.db)
        con.execute("insert into customers values (7, 'Chidi')")
        con.commit()
        con.close()
        self.assertEqual(self.one("references", {"from": "orders.customer_id", "to": "customers.id"}).status, "ok")

    def test_fresh(self):
        self.assertEqual(self.one("fresh", {"column": "orders.placed_on", "within": "2 days"}).status, "ok")
        r = self.one("fresh", {"column": "orders.placed_on", "within": "12 hours"})
        self.assertEqual((r.status, r.sample), ("fail", [["2026-01-30 09:00:00", "2026-01-30 12:00:00"]]))
        r = self.one("fresh", {"column": "orders.placed_on", "within": "1 week"}, now=datetime(2026, 3, 1))
        self.assertEqual(r.rows, 1)

    def test_fresh_reads_both_date_forms(self):
        # 11 is stored with a T, the others with a space
        con = sqlite3.connect(self.db)
        con.execute("delete from orders where id > 11")
        con.commit()
        con.close()
        fresh = {"column": "orders.placed_on", "within": "6 hours"}
        self.assertEqual(self.one("fresh", fresh, now=datetime(2026, 1, 30)).status, "ok")
        self.assertEqual(self.one("fresh", fresh, now=datetime(2026, 1, 30, 0, 31)).status, "fail")

    def test_fresh_on_an_empty_table(self):
        con = sqlite3.connect(self.db)
        con.execute("delete from orders")
        con.commit()
        con.close()
        r = self.one("fresh", {"column": "orders.placed_on", "within": "2 days"})
        self.assertEqual((r.status, r.sample[0][0]), ("fail", None))

    def test_rows(self):
        self.assertEqual(self.one("rows", {"table": "orders", "min": 1}).status, "ok")
        r = self.one("rows", {"table": "orders", "min": 6})
        self.assertEqual(r.sample, [[5, "at least 6"]])
        self.assertEqual(self.one("rows", {"table": "orders", "max": 4}).sample, [[5, "at most 4"]])
        self.assertEqual(self.one("rows", {"table": "orders", "min": 1, "max": 5}).status, "ok")

    def test_warn_does_not_fail(self):
        self.assertEqual(self.one("unique", "orders.id", "warn").status, "warn")


class Names(unittest.TestCase):
    def test_only_plain_names_get_into_the_sql(self):
        bad = ["orders", "orders.", ".id", "orders.id; drop table orders", 'orders."id"', "orders.id--",
               "orders.id or 1=1", "a.b.c.d", "orders.1d", "orders.id\n", "", 7, None]
        for value in bad:
            for kind, arg in (("unique", value), ("not_null", value), ("unique", ["orders.id", value]),
                              ("references", {"from": value, "to": "orders.id"}),
                              ("references", {"from": "orders.id", "to": value}),
                              ("fresh", {"column": value, "within": "1 day"})):
                with self.subTest(kind=kind, value=value), self.assertRaises(ConfigError):
                    compile_sql(Check("c", kind, arg))
        for value in ["orders; drop table orders", "main.orders.id", 'orders"', "", None]:
            with self.subTest(table=value), self.assertRaises(ConfigError):
                compile_sql(Check("c", "rows", {"table": value, "min": 1}))

    def test_names_are_quoted(self):
        self.assertEqual(compile_sql(Check("c", "not_null", "main.order.select")),
                         'select * from "main"."order" where "select" is null')
        self.assertIn('from "main"."orders")', compile_sql(Check("c", "rows", {"table": "main.orders", "max": 3})))

    def test_other_values_are_checked_too(self):
        for kind, arg in (("rows", {"table": "orders"}), ("rows", {"table": "orders", "min": "1 or 1=1"}),
                          ("rows", {"table": "orders", "min": -1}), ("rows", {"table": "orders", "least": 1}),
                          ("fresh", {"column": "orders.placed_on", "within": "soon"}),
                          ("fresh", {"column": "orders.placed_on", "within": "1 day' or '1'='1"}),
                          ("references", "orders.id"), ("sql", "  ")):
            with self.subTest(kind=kind, arg=arg), self.assertRaises(ConfigError):
                compile_sql(Check("c", kind, arg))

    def test_fresh_for_duckdb(self):
        sql = compile_sql(Check("c", "fresh", {"column": "orders.placed_on", "within": "2 days"}), "duckdb", NOW)
        self.assertIn("timestamp '2026-01-29 00:00:00'", sql)
        self.assertIn('max(cast("placed_on" as timestamp))', sql)


class ChecksFile(Shop):
    def test_load(self):
        path = self.write('[[check]]\nname = "a"\nunique = "orders.id"\nseverity = "warn"\n')
        database, checks = load(path)
        self.assertEqual((database, checks), ("shop.db", [Check("a", "unique", "orders.id", "warn")]))

    def test_mistakes_are_caught(self):
        for body in ('[[check]]\nunique = "orders.id"\n',                                   # no name
                     '[[check]]\nname = "a"\n',                                              # nothing to check
                     '[[check]]\nname = "a"\nunique = "orders.id"\nsql = "select 1"\n',     # two things
                     '[[check]]\nname = "a"\nnot-null = "orders.id"\nsql = "select 1"\n',   # a typo
                     '[[check]]\nname = "a"\nsql = "select 1"\nseverity = "fatal"\n',
                     '[[check]]\nname = "a"\nsql = "select 1"\n[[check]]\nname = "a"\nsql = "select 2"\n',
                     '[[check]\nname = "a"\n',                                               # not TOML
                     ''):
            with self.subTest(body=body), self.assertRaises(ConfigError):
                load(self.write(body))
        with self.assertRaises(ConfigError):
            load(self.dir / "missing.toml")


class CommandLine(Shop):
    GOOD = '[[check]]\nname = "customers are unique"\nunique = "customers.id"\n'
    BAD = '[[check]]\nname = "orders are unique"\nunique = "orders.id"\n'
    SOFT = '[[check]]\nname = "orders have totals"\nnot_null = "orders.total"\nseverity = "warn"\n'
    BROKEN = '[[check]]\nname = "typo"\nsql = "select id from ordrs"\n'

    def test_exit_codes(self):
        self.assertEqual(call("run", self.write(self.GOOD))[0], 0)
        self.assertEqual(call("run", self.write(self.GOOD + self.SOFT))[0], 0)
        self.assertEqual(call("run", self.write(self.GOOD + self.BAD))[0], 1)

    def test_report(self):
        code, out, _ = call("run", self.write(self.GOOD + self.BAD + self.SOFT))
        lines = out.splitlines()
        self.assertRegex(lines[0], r"^ok    customers are unique +0 rows +\d")
        self.assertRegex(lines[1], r"^FAIL  orders are unique +1 row +\d")
        self.assertEqual(lines[2:4], ["      id  times", "      11  2"])
        self.assertRegex(lines[4], r"^WARN  orders have totals +1 row ")
        self.assertEqual(lines[-1], "3 checks: 1 ok, 1 warning, 1 failed")
        self.assertNotIn("\033", out)

    def test_a_broken_query_is_reported_and_the_run_goes_on(self):
        code, out, _ = call("run", self.write(self.BROKEN + self.GOOD))
        self.assertEqual(code, 1)
        self.assertIn("query failed: no such table: ordrs", out)
        self.assertIn("ok    customers are unique", out)
        soft = self.BROKEN + 'severity = "warn"\n'
        self.assertEqual(call("run", self.write(soft))[0], 1)

    def test_sample(self):
        many = '[[check]]\nname = "many"\nsql = "select id from orders order by id"\n'
        _, out, _ = call("run", self.write(many), "--sample", 2)
        self.assertIn("      10\n      11\n      and 3 more\n", out)
        _, out, _ = call("run", self.write(many), "--sample", 0)
        self.assertRegex(out, r"FAIL  many +5 rows +[\d.]+ m?s\n\n1 check:")

    def test_only(self):
        path = self.write(self.GOOD + self.BAD)
        code, out, _ = call("run", path, "--only", "CUSTOMERS")
        self.assertEqual(code, 0)
        self.assertNotIn("orders", out)
        code, _, err = call("run", path, "--only", "nothing")
        self.assertEqual(code, 2)
        self.assertIn("no check has 'nothing'", err)

    def test_json(self):
        code, out, _ = call("run", self.write(self.GOOD + self.BAD + self.BROKEN), "--json")
        doc = json.loads(out)
        self.assertEqual((code, doc["ok"], Path(doc["database"]).name), (1, False, "shop.db"))
        good, bad, broken = doc["checks"]
        self.assertEqual(set(good), {"name", "severity", "status", "rows", "seconds", "columns", "sample", "error"})
        self.assertEqual((good["status"], good["rows"], good["error"]), ("ok", 0, None))
        self.assertEqual((bad["status"], bad["columns"], bad["sample"]), ("fail", ["id", "times"], [[11, 2]]))
        self.assertEqual((broken["status"], broken["error"]), ("fail", "no such table: ordrs"))

    def test_now(self):
        fresh = '[[check]]\nname = "recent"\nfresh = { column = "orders.placed_on", within = "2 days" }\n'
        self.assertEqual(call("run", self.write(fresh), "--now", "2026-01-31T00:00:00")[0], 0)
        self.assertEqual(call("run", self.write(fresh), "--now", "2026-02-14")[0], 1)
        self.assertEqual(call("run", self.write(fresh))[0], 1)   # the real clock is long past January 2026

    def test_show(self):
        code, out, _ = call("show", self.write(self.BAD + self.BROKEN))
        self.assertEqual(code, 0)
        self.assertIn('-- orders are unique\nselect "id", count(*) as times from "orders"', out)
        self.assertIn("-- typo\nselect id from ordrs;\n", out)

    def test_which_database(self):
        elsewhere = self.dir / "other"
        elsewhere.mkdir()
        con = sqlite3.connect(elsewhere / "empty.db")
        con.execute("create table customers (id integer)")
        con.close()
        path = self.write(self.GOOD + self.BAD)
        code, out, _ = call("run", path, "--db", elsewhere / "empty.db")
        self.assertEqual(code, 1)
        self.assertIn("no such table: orders", out)
        code, _, err = call("run", self.write(self.GOOD, database='database = "gone.db"\n'))
        self.assertEqual(code, 2)
        self.assertIn("no database at", err)
        code, _, err = call("run", self.write(self.GOOD, database=""))
        self.assertEqual((code, "pass --db" in err), (2, True))

    def test_a_bad_checks_file_stops_before_anything_runs(self):
        code, out, err = call("run", self.write(self.GOOD + '[[check]]\nname = "x"\nunique = "orders.id; drop table orders"\n'))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("'x'", err)


class ReadOnly(Shop):
    def test_a_check_cannot_write(self):
        for sql in ("delete from orders", "insert into customers values (9, 'Eve')", "drop table orders"):
            r = self.one("sql", sql)
            self.assertEqual(r.status, "fail")
            self.assertIn("readonly", r.error)
        con = connect(self.db)
        self.addCleanup(con.close)
        self.assertEqual(con.execute("select count(*) from orders").fetchone()[0], 5)
        self.assertEqual(con.execute("select count(*) from customers").fetchone()[0], 2)


class DuckDB(unittest.TestCase):
    def setUp(self):
        try:
            import duckdb
        except ImportError:
            self.skipTest("duckdb is not installed")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "shop.duckdb"
        con = duckdb.connect(str(self.db))
        con.execute("create table customers (id integer, name varchar)")
        con.execute("create table orders (id integer, customer_id integer, placed_on timestamp, total double)")
        con.execute("insert into customers values (1, 'Ada'), (2, 'Bram')")
        con.execute("""insert into orders values
            (10, 1, '2026-01-28 10:00:00', 5.0), (11, 2, '2026-01-29 18:30:00', 7.5),
            (11, 2, '2026-01-29 18:30:00', 7.5), (12, null, '2026-01-30 08:00:00', null),
            (13, 7, '2026-01-30 09:00:00', 1.0)""")
        con.close()

    def test_every_kind(self):
        checks = [
            Check("sql", "sql", "select id from orders where total < 2"),
            Check("unique", "unique", "orders.id"),
            Check("not_null", "not_null", "orders.total"),
            Check("references", "references", {"from": "orders.customer_id", "to": "customers.id"}),
            Check("stale", "fresh", {"column": "orders.placed_on", "within": "12 hours"}),
            Check("rows", "rows", {"table": "orders", "min": 6}),
            Check("fresh", "fresh", {"column": "orders.placed_on", "within": "2 days"}),
            Check("customers", "unique", "customers.id"),
            Check("typo", "sql", "select id from ordrs"),
            Check("write", "sql", "delete from orders"),
        ]
        got = {r.name: r for r in run(self.db, checks, now=NOW)}
        self.assertEqual({n: r.rows for n, r in got.items() if not r.error},
                         {"sql": 1, "unique": 1, "not_null": 1, "references": 1, "stale": 1, "rows": 1,
                          "fresh": 0, "customers": 0})
        self.assertEqual(got["unique"].sample, [[11, 2]])
        self.assertEqual(got["rows"].sample, [[5, "at least 6"]])
        self.assertEqual(got["stale"].sample, [[datetime(2026, 1, 30, 9), datetime(2026, 1, 30, 12)]])
        self.assertIn("ordrs", got["typo"].error)
        self.assertIn("read-only", got["write"].error)

    def test_command_line(self):
        checks = self.db.parent / "checks.toml"
        checks.write_text('database = "shop.duckdb"\n[[check]]\nname = "recent"\n'
                          'fresh = { column = "orders.placed_on", within = "12 hours" }\n')
        code, out, _ = call("run", checks, "--now", "2026-01-31", "--json")
        doc = json.loads(out)
        self.assertEqual((code, doc["checks"][0]["sample"]), (1, [["2026-01-30 09:00:00", "2026-01-30 12:00:00"]]))


if __name__ == "__main__":
    unittest.main()
