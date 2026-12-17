import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import __version__
from .checks import ConfigError, compile_sql, load
from .runner import dialect, run

LABEL = {"ok": "ok", "warn": "WARN", "fail": "FAIL"}
COLOUR = {"ok": "32", "warn": "33", "fail": "31"}


def took(seconds):
    return f"{seconds:.2f} s" if seconds >= 1 else f"{seconds * 1000:.1f} ms"


def cell(value):
    text = "null" if value is None else str(value)
    return text if len(text) <= 40 else text[:37] + "..."


def grid(columns, rows, indent="      "):
    table = [[cell(v) for v in row] for row in [columns] + rows]
    widths = [max(len(r[i]) for r in table) for i in range(len(columns))]
    return [indent + "  ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip() for row in table]


def report(results, colour):
    width = max(len(r.name) for r in results)
    lines = []
    for r in results:
        label = LABEL[r.status].ljust(4)
        if colour:
            label = f"\033[{COLOUR[r.status]}m{label}\033[0m"
        found = "" if r.error else f"{r.rows} row{'' if r.rows == 1 else 's'}"
        lines.append(f"{label}  {r.name.ljust(width)}  {found:>9}  {took(r.seconds):>8}")
        if r.error:
            lines.append(f"      query failed: {r.error}")
        elif r.rows and r.sample:
            lines += grid(r.columns, r.sample)
            if r.rows > len(r.sample):
                lines.append(f"      and {r.rows - len(r.sample)} more")
    n = {s: sum(r.status == s for r in results) for s in LABEL}
    lines.append("")
    lines.append(f"{len(results)} check{'' if len(results) == 1 else 's'}: {n['ok']} ok, "
                 f"{n['warn']} warning{'' if n['warn'] == 1 else 's'}, {n['fail']} failed")
    return "\n".join(lines)


def setup(args):
    database, checks = load(args.checks)
    if args.only:
        checks = [c for c in checks if args.only.lower() in c.name.lower()]
        if not checks:
            raise ConfigError(f"no check has {args.only!r} in its name")
    if args.db:
        db = Path(args.db)
    elif isinstance(database, str) and database:
        db = Path(args.checks).parent / database   # relative to the checks file, not to where you ran it
    else:
        raise ConfigError("no database: set database = \"...\" in the checks file or pass --db")
    return db, checks


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sql-data-checks", description="Data checks as plain SQL.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("run", "run the checks"), ("show", "print the SQL each check runs")):
        p = sub.add_parser(name, help=text)
        p.add_argument("checks", help="the checks file, e.g. checks.toml")
        p.add_argument("--db", help="database to check instead of the one named in the file")
        p.add_argument("--only", metavar="TEXT", help="only the checks with this in their name")
        p.add_argument("--now", type=datetime.fromisoformat, metavar="WHEN",
                       help="what \"fresh\" counts back from, e.g. 2026-01-31T00:00:00 (default: this computer's clock)")
        if name == "run":
            p.add_argument("--sample", type=int, default=5, metavar="N", help="offending rows to show per check (default 5)")
            p.add_argument("--json", action="store_true", help="print the results as JSON")
    args = parser.parse_args(argv)

    try:
        db, checks = setup(args)
        if args.command == "show":
            for c in checks:
                print(f"-- {c.name}\n{compile_sql(c, dialect(db), args.now)};\n")
            return 0
        results = run(db, checks, args.sample, args.now)
    except ConfigError as e:
        print(f"sql-data-checks: {e}", file=sys.stderr)
        return 2

    failed = any(r.status == "fail" for r in results)
    if args.json:
        print(json.dumps({"database": str(db), "ok": not failed, "checks": [asdict(r) for r in results]},
                         indent=2, default=str))
    else:
        print(report(results, sys.stdout.isatty()))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
