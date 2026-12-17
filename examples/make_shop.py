# Builds examples/shop.db: a tiny shop with a few things wrong with it on purpose.
#   python examples/make_shop.py
#   python -m sql_data_checks run examples/checks.toml
import sqlite3
from pathlib import Path

out = Path(__file__).parent / "shop.db"
out.unlink(missing_ok=True)
db = sqlite3.connect(out)
db.executescript("""
create table customers (id integer primary key, name text, email text);
create table orders (id integer, customer_id integer, placed_on text, total real);
create table order_lines (id integer primary key, order_id integer, item text, quantity integer, price real);

insert into customers values
  (1, 'Ada',   'ada@example.com'),
  (2, 'Bram',  'bram@example.com'),
  (3, 'Chidi', 'chidi@example.com'),
  (4, 'Dora',  'bram@example.com');      -- same email as Bram

insert into orders values
  (100, 1,    '2026-03-02 09:14:00', 42.50),
  (101, 2,    '2026-03-02 11:40:00', 81.00),  -- the lines add up to 18.00
  (102, null, '2026-03-03 16:05:00', 7.25),   -- nobody ordered this
  (103, 3,    '2026-03-04 08:30:00', 9.00),
  (104, 1,    '2026-03-05 13:22:00', 61.00),
  (104, 1,    '2026-03-05 13:22:00', 61.00);  -- 104 twice

insert into order_lines values
  (1, 100, 'olive oil', 2, 12.00),
  (2, 100, 'honey',     1, 18.50),
  (3, 101, 'figs',      3, 6.00),
  (4, 102, 'bread',     1, 7.25),
  (5, 103, 'cheese',    1, 9.00),
  (6, 107, 'wine',      2, 30.50);     -- order 107 does not exist
""")
db.commit()
db.close()
print("wrote", out)
