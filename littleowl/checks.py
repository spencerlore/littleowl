# Reads a checks file and turns each check into one SQL query.
# Whatever rows that query returns are the problem.
import re
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta

KINDS = ("sql", "unique", "not_null", "references", "fresh", "rows")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
SPAN = re.compile(r"\s*(\d+)\s*(minute|hour|day|week)s?\s*\Z")


class ConfigError(Exception):
    pass


@dataclass
class Check:
    name: str
    kind: str
    arg: object
    severity: str = "error"


def load(path):
    try:
        with open(path, "rb") as f:
            doc = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}")
    checks, seen = [], set()
    for n, entry in enumerate(doc.get("check", []), 1):
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"check {n} has no name")
        if name in seen:
            raise ConfigError(f"two checks are called {name!r}")
        seen.add(name)
        kinds = [k for k in KINDS if k in entry]
        if len(kinds) != 1:
            raise ConfigError(f"{name!r} needs exactly one of: {', '.join(KINDS)}")
        extra = set(entry) - {"name", "severity", kinds[0]}
        if extra:
            raise ConfigError(f"{name!r} has a key I don't know: {', '.join(sorted(extra))}")
        severity = entry.get("severity", "error")
        if severity not in ("error", "warn"):
            raise ConfigError(f"{name!r}: severity is \"error\" or \"warn\", not {severity!r}")
        checks.append(Check(name, kinds[0], entry[kinds[0]], severity))
    if not checks:
        raise ConfigError(f"{path}: no [[check]] entries")
    return doc.get("database"), checks


# Shorthand values are pasted into the SQL, so only plain names get through,
# and every part is quoted.
def parts(text, least, most, shape):
    bits = text.split(".") if isinstance(text, str) else []
    if not least <= len(bits) <= most or not all(NAME.match(b) for b in bits):
        raise ConfigError(f"{text!r} should be a plain {shape} name")
    return [f'"{b}"' for b in bits]


def table(text):
    return ".".join(parts(text, 1, 2, "table"))


def column(text):
    bits = parts(text, 2, 3, "table.column")
    return ".".join(bits[:-1]), bits[-1]


def number(value, what):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConfigError(f"{what} should be a whole number, not {value!r}")
    return value


def need(arg, keys, kind):
    if not isinstance(arg, dict) or not set(arg) <= set(keys):
        raise ConfigError(f"{kind} takes {{ {', '.join(keys)} }}")
    return arg


def compile_sql(check, dialect="sqlite", now=None):
    kind, arg = check.kind, check.arg
    try:
        if kind == "sql":
            if not isinstance(arg, str) or not arg.strip():
                raise ConfigError("sql is empty")
            return arg.strip().rstrip(";").rstrip()

        if kind == "unique":
            cols = [arg] if isinstance(arg, str) else arg
            if not isinstance(cols, list) or not cols:
                raise ConfigError("unique takes a table.column, or a list of them")
            pairs = [column(c) for c in cols]
            if len({t for t, _ in pairs}) != 1:
                raise ConfigError("the columns in unique must come from one table")
            names = ", ".join(c for _, c in pairs)
            # Rows with a null in the key are left out, the way a unique constraint does it.
            filled = " and ".join(f"{c} is not null" for _, c in pairs)
            return (f"select {names}, count(*) as times from {pairs[0][0]} "
                    f"where {filled} group by {names} having count(*) > 1")

        if kind == "not_null":
            t, c = column(arg)
            return f"select * from {t} where {c} is null"

        if kind == "references":
            arg = need(arg, ("from", "to"), kind)
            ct, cc = column(arg.get("from"))
            pt, pc = column(arg.get("to"))
            return (f"select c.* from {ct} as c left join {pt} as p on c.{cc} = p.{pc} "
                    f"where c.{cc} is not null and p.{pc} is null")

        if kind == "fresh":
            arg = need(arg, ("column", "within"), kind)
            t, c = column(arg.get("column"))
            cutoff = ((now or datetime.now()) - span(arg.get("within"))).strftime("%Y-%m-%d %H:%M:%S")
            # sqlite keeps dates as text, so datetime() puts both sides in the same form.
            if dialect == "duckdb":
                latest, wanted = f"max(cast({c} as timestamp))", f"timestamp '{cutoff}'"
            else:
                latest, wanted = f"max(datetime({c}))", f"'{cutoff}'"
            return (f"select latest, {wanted} as wanted_after from (select {latest} as latest from {t}) as t "
                    f"where latest is null or latest < {wanted}")

        if kind == "rows":
            arg = need(arg, ("table", "min", "max"), kind)
            lo, hi = arg.get("min"), arg.get("max")
            if lo is None and hi is None:
                raise ConfigError("rows needs a min, a max or both")
            tests, wanted = [], []
            if lo is not None:
                tests.append(f"n < {number(lo, 'min')}")
                wanted.append(f"at least {lo}")
            if hi is not None:
                tests.append(f"n > {number(hi, 'max')}")
                wanted.append(f"at most {hi}")
            return (f"select n as row_count, '{' and '.join(wanted)}' as wanted "
                    f"from (select count(*) as n from {table(arg.get('table'))}) as t where {' or '.join(tests)}")
    except ConfigError as e:
        raise ConfigError(f"{check.name!r}: {e}") from None
    raise ConfigError(f"{check.name!r}: unknown kind {kind}")


def span(text):
    m = SPAN.match(text) if isinstance(text, str) else None
    if not m:
        raise ConfigError(f"within should look like \"2 days\" or \"36 hours\", not {text!r}")
    return timedelta(**{m[2] + "s": int(m[1])})
