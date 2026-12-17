import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .checks import ConfigError, compile_sql


@dataclass
class Result:
    name: str
    severity: str
    status: str            # ok, warn or fail
    rows: int = 0
    seconds: float = 0.0
    columns: list = field(default_factory=list)
    sample: list = field(default_factory=list)
    error: str | None = None


def dialect(path):
    return "duckdb" if Path(path).suffix.lower() in (".duckdb", ".ddb") else "sqlite"


# Read-only on purpose: a check should never be able to change what it is checking.
def connect(path):
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"no database at {path}")
    if dialect(path) == "duckdb":
        try:
            import duckdb
        except ImportError:
            raise ConfigError(f"{path.name} is a DuckDB file: pip install duckdb to check it") from None
        return duckdb.connect(str(path), read_only=True)
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def run_check(con, check, sql, sample=5):
    start = time.perf_counter()
    try:
        cur = con.cursor()
        cur.execute(sql)
        columns = [d[0] for d in cur.description or []]
        first = [list(r) for r in cur.fetchmany(sample)] if sample > 0 else []
        count = len(first)
        # Count the rest without holding on to them.
        while chunk := cur.fetchmany(2000):
            count += len(chunk)
    except Exception as e:  # sqlite3.Error or duckdb.Error; either way the run carries on
        return Result(check.name, check.severity, "fail", seconds=time.perf_counter() - start,
                      error=" ".join(str(e).split()))
    status = "ok" if count == 0 else "warn" if check.severity == "warn" else "fail"
    return Result(check.name, check.severity, status, count, time.perf_counter() - start, columns, first)


def run(db, checks, sample=5, now=None):
    con = connect(db)
    try:
        return [run_check(con, c, compile_sql(c, dialect(db), now), sample) for c in checks]
    finally:
        con.close()
