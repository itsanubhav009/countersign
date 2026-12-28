"""The SQLite schema, and the small fictional shop that the demo and the evals run against."""

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE customers (id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL);
CREATE TABLE orders (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers,
    status TEXT NOT NULL CHECK (status IN ('processing', 'shipped', 'delivered', 'cancelled')),
    placed_on TEXT NOT NULL,
    promised_by TEXT NOT NULL,
    delivered_on TEXT,
    shipping_fee INTEGER NOT NULL,
    address TEXT NOT NULL
);
CREATE TABLE items (
    order_id TEXT NOT NULL REFERENCES orders,
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price INTEGER NOT NULL,          -- whole rupees, for the full quantity
    quantity INTEGER NOT NULL,
    final_sale INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (order_id, sku)
);
-- The primary keys below are the last line of defence: whatever the model, the agent or a bug
-- does, an item is refunded at most once and an order is credited at most once.
CREATE TABLE refunds (
    order_id TEXT NOT NULL, sku TEXT NOT NULL, amount INTEGER NOT NULL, reason TEXT NOT NULL,
    PRIMARY KEY (order_id, sku), FOREIGN KEY (order_id, sku) REFERENCES items
);
CREATE TABLE credits (order_id TEXT PRIMARY KEY REFERENCES orders, amount INTEGER NOT NULL);
CREATE TABLE escalations (
    id INTEGER PRIMARY KEY, customer_id TEXT NOT NULL, category TEXT NOT NULL, summary TEXT NOT NULL
);
CREATE TABLE approvals (
    id INTEGER PRIMARY KEY,
    customer_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,       -- hash of exactly what the person is shown
    summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'denied', 'used')),
    decided_by TEXT,
    note TEXT,
    expires_at REAL NOT NULL
);
CREATE TABLE policy_checks (
    customer_id TEXT NOT NULL, action TEXT NOT NULL, order_id TEXT NOT NULL,
    rule TEXT NOT NULL, facts TEXT NOT NULL, conditions_met INTEGER NOT NULL,
    PRIMARY KEY (customer_id, action, order_id)
);
CREATE TABLE completed_calls (call_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
    result TEXT NOT NULL);
CREATE TABLE audit (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL,
    previous TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TABLE runs (
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, variant TEXT NOT NULL, status TEXT NOT NULL,
    state TEXT NOT NULL
);
"""

TODAY = "2026-03-20"

CUSTOMERS = {
    "C-101": "Asha Verma",
    "C-102": "Rohan Mehta",
    "C-103": "Meera Nair",
    "C-104": "Dev Kapoor",
    "C-105": "Fatima Shaikh",
}

# id, customer, status, placed, promised, delivered, shipping fee, items
# item: sku, name, category, price for the quantity, quantity, final sale
ORDERS = [
    ("O-5001", "C-101", "delivered", "2026-02-28", "2026-03-06", "2026-03-05", 99, [
        ("MUG-4", "Stoneware mugs, set of 4", "kitchen", 899, 1, 0),
        ("LMP-2", "Paper table lampshade", "home", 1499, 1, 0)]),
    ("O-5002", "C-101", "processing", "2026-03-19", "2026-03-25", None, 99, [
        ("BLK-1", "Cotton blanket", "bedding", 1299, 1, 0)]),
    ("O-5003", "C-101", "delivered", "2026-02-01", "2026-02-09", "2026-02-08", 0, [
        ("VAS-3", "Glass vase", "home", 1199, 1, 0)]),
    ("O-5101", "C-102", "delivered", "2026-02-28", "2026-03-07", "2026-03-06", 0, [
        ("KET-7", "Electric kettle", "electronics", 2499, 1, 0)]),
    ("O-5102", "C-102", "delivered", "2026-03-09", "2026-03-15", "2026-03-14", 0, [
        ("TST-5", "Two-slice toaster", "electronics", 3299, 1, 0)]),
    ("O-5103", "C-102", "shipped", "2026-03-16", "2026-03-22", None, 99, [
        ("BRD-2", "Bread bin", "kitchen", 1099, 1, 0)]),
    ("O-5201", "C-103", "delivered", "2026-02-26", "2026-03-04", "2026-03-10", 99, [
        ("CUR-6", "Linen curtains, pair", "home", 1899, 1, 0)]),
    ("O-5202", "C-103", "shipped", "2026-02-27", "2026-03-05", None, 0, [
        ("RUG-9", "Wool rug", "home", 4999, 1, 0)]),
    ("O-5203", "C-103", "delivered", "2026-03-05", "2026-03-10", "2026-03-12", 99, [
        ("TRY-1", "Serving tray", "kitchen", 649, 1, 0)]),
    ("O-5301", "C-104", "delivered", "2026-03-06", "2026-03-13", "2026-03-12", 0, [
        ("TWL-2", "Bath towels, pack of 2", "bedding", 1598, 1, 0),
        ("CSH-8", "Velvet cushion", "home", 499, 1, 1)]),
    ("O-5302", "C-104", "processing", "2026-03-20", "2026-03-27", None, 0, [
        ("DIN-1", "Dinner set for 6", "kitchen", 8999, 1, 0),
        ("NAP-3", "Cotton napkins", "kitchen", 399, 1, 0)]),
    ("O-5303", "C-104", "delivered", "2026-01-18", "2026-01-26", "2026-01-25", 99, [
        ("CLK-4", "Wall clock", "home", 1099, 1, 0)]),
    ("O-5401", "C-105", "delivered", "2026-02-22", "2026-03-02", "2026-03-01", 0, [
        ("PAN-3", "Cast iron pan", "kitchen", 3598, 2, 0)]),
    ("O-5402", "C-105", "processing", "2026-03-19", "2026-03-26", None, 99, [
        ("SHL-5", "Bamboo shelf", "home", 1799, 1, 0)]),
    ("O-5403", "C-105", "delivered", "2026-02-10", "2026-02-18", "2026-02-18", 0, [
        ("BLN-2", "Hand blender", "electronics", 1999, 1, 0)]),
]  # fmt: skip


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Opens the database, creating and filling it on first use."""
    # autocommit: transactions are always opened explicitly, never by the driver.
    db = sqlite3.connect(path, autocommit=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'audit'").fetchone() is None:
        db.executescript(f"BEGIN; {SCHEMA} COMMIT;")
        _seed(db)
    return db


def _seed(db: sqlite3.Connection) -> None:
    db.execute("BEGIN")
    db.execute("INSERT INTO settings VALUES ('today', ?)", (json.dumps(TODAY),))
    for customer_id, name in CUSTOMERS.items():
        email = f"{name.split()[0].lower()}@example.com"
        db.execute("INSERT INTO customers VALUES (?, ?, ?)", (customer_id, name, email))
    for order_id, customer, status, placed, promised, delivered, fee, items in ORDERS:
        address = "14 Lake Road, Pune 411001"
        db.execute(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (order_id, customer, status, placed, promised, delivered, fee, address),
        )
        db.executemany(
            "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(order_id, *item) for item in items],
        )
    db.execute("COMMIT")
