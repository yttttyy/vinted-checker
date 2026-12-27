"""SQLite storage. One connection shared between threads, guarded by a lock."""
import os
import sqlite3
import threading
import time

DB_PATH = os.environ.get("VC_DB", os.path.join(os.path.dirname(__file__), "..", "data", "checker.db"))

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS filters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT 'lt',
    search_text TEXT DEFAULT '',
    catalog_ids TEXT DEFAULT '',
    brand_ids TEXT DEFAULT '',
    size_ids TEXT DEFAULT '',
    status_ids TEXT DEFAULT '',
    price_from REAL,
    price_to REAL,
    include_words TEXT DEFAULT '',
    exclude_words TEXT DEFAULT '',
    extra_params TEXT DEFAULT '',
    show_from REAL,  -- price limits applied to the feed only, everything is still collected
    show_to REAL,
    ai_prompt TEXT DEFAULT '',
    sort_mode TEXT DEFAULT 'new',  -- new | relevance | both
    last_rel REAL,
    interval_sec INTEGER DEFAULT 120,
    min_profit REAL DEFAULT 5,
    min_discount REAL DEFAULT 0.25,
    shipping_cost REAL DEFAULT 3.5,
    resale_discount REAL DEFAULT 0.05,
    min_samples INTEGER DEFAULT 10,
    window_days INTEGER DEFAULT 14,
    enabled INTEGER DEFAULT 1,
    notify INTEGER DEFAULT 1,
    created_at REAL,
    last_run REAL,
    last_error TEXT,
    last_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filter_id INTEGER NOT NULL,
    vinted_id INTEGER NOT NULL,
    title TEXT, brand TEXT, size TEXT, status TEXT,
    price REAL, total REAL, currency TEXT,
    url TEXT, photo TEXT, seller TEXT, seller_id INTEGER,
    favourites INTEGER DEFAULT 0, views INTEGER DEFAULT 0,
    created_ts REAL, first_seen REAL, last_seen REAL,
    ref_price REAL, ref_n INTEGER, ref_level TEXT,
    cost REAL, expected_sale REAL, profit REAL, roi REAL, discount REAL,
    score REAL, is_deal INTEGER DEFAULT 0, notified INTEGER DEFAULT 0,
    starred INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0,
    state TEXT DEFAULT 'active',
    ai_match TEXT, ai_reason TEXT, ai_ts REAL, ai_sent INTEGER DEFAULT 0,
    UNIQUE(filter_id, vinted_id)
);
CREATE INDEX IF NOT EXISTS ix_items_filter_seen ON items(filter_id, first_seen);
CREATE INDEX IF NOT EXISTS ix_items_vinted ON items(vinted_id);
CREATE INDEX IF NOT EXISTS ix_items_deal ON items(is_deal, first_seen);
CREATE TABLE IF NOT EXISTS price_history (
    vinted_id INTEGER, price REAL, ts REAL
);
CREATE INDEX IF NOT EXISTS ix_ph ON price_history(vinted_id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS scan_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, filter_id INTEGER, ts REAL,
    fetched INTEGER, new INTEGER, deals INTEGER, error TEXT, duration REAL
);
"""


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        # migrations for databases created by older versions
        cols = {r[1] for r in _conn.execute("PRAGMA table_info(filters)")}
        if "extra_params" not in cols:
            _conn.execute("ALTER TABLE filters ADD COLUMN extra_params TEXT DEFAULT ''")
        for col in ("show_from", "show_to"):
            if col not in cols:
                _conn.execute(f"ALTER TABLE filters ADD COLUMN {col} REAL")
        if "ai_prompt" not in cols:
            _conn.execute("ALTER TABLE filters ADD COLUMN ai_prompt TEXT DEFAULT ''")
        if "sort_mode" not in cols:
            _conn.execute("ALTER TABLE filters ADD COLUMN sort_mode TEXT DEFAULT 'new'")
            _conn.execute("ALTER TABLE filters ADD COLUMN last_rel REAL")
        icols = {r[1] for r in _conn.execute("PRAGMA table_info(items)")}
        for col, typ in (("ai_match", "TEXT"), ("ai_reason", "TEXT"), ("ai_ts", "REAL"), ("ai_sent", "INTEGER DEFAULT 0")):
            if col not in icols:
                _conn.execute(f"ALTER TABLE items ADD COLUMN {col} {typ}")
        _conn.commit()
    return _conn


def query(sql: str, args=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql: str, args=()) -> dict | None:
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql: str, args=()) -> int:
    with _lock:
        c = conn()
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid


def executemany(sql: str, rows) -> None:
    with _lock:
        c = conn()
        c.executemany(sql, rows)
        c.commit()


def get_setting(key: str, default: str = "") -> str:
    r = one("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default


def set_setting(key: str, value: str) -> None:
    execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))


def now() -> float:
    return time.time()
