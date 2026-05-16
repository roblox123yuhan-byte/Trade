"""SQLite persistence. All schemas live here."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from config import CONFIG

_LOCK = threading.Lock()


SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,                  -- long/short (long only for MVP)
    status TEXT NOT NULL,                -- OPEN, CLOSED, CANCELLED
    entry_time TEXT, exit_time TEXT,
    entry_price REAL, exit_price REAL,
    qty REAL,
    stop_price REAL, tp1_price REAL, tp2_price REAL,
    trailing_stop REAL,
    slippage_bps REAL,
    commission_gbp REAL,
    fx_usdgbp REAL,
    risk_gbp REAL,
    realised_pnl_usd REAL,
    realised_pnl_gbp REAL,
    exit_reason TEXT,
    entry_rationale TEXT,
    exit_rationale TEXT,
    red_flag_score REAL,
    red_flag_detail TEXT,
    quote_ts TEXT,
    data_provider TEXT,
    feed_quality TEXT,
    is_paper INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    last REAL, bid REAL, ask REAL,
    spread_pct REAL, rel_vol REAL,
    dollar_vol REAL, vwap REAL,
    above_vwap INTEGER,
    decision TEXT,            -- CANDIDATE, ACCEPTED, REJECTED
    reason TEXT,
    red_flag_score REAL,
    red_flag_detail TEXT,
    rr REAL,
    feed_quality TEXT
);

CREATE TABLE IF NOT EXISTS equity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    balance_gbp REAL,
    open_pnl_gbp REAL,
    total_equity_gbp REAL
);

CREATE TABLE IF NOT EXISTS engine_state (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(CONFIG.db_path, check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def cursor():
    with _LOCK:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init_db() -> None:
    with cursor() as conn:
        conn.executescript(SCHEMA)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- writes ---
def log_scan(rows: Iterable[dict[str, Any]]) -> None:
    rows = list(rows)
    if not rows:
        return
    cols = [
        "ts", "symbol", "last", "bid", "ask", "spread_pct", "rel_vol",
        "dollar_vol", "vwap", "above_vwap", "decision", "reason",
        "red_flag_score", "red_flag_detail", "rr", "feed_quality",
    ]
    with cursor() as conn:
        conn.executemany(
            f"INSERT INTO scans ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            [tuple(r.get(c) for c in cols) for r in rows],
        )


def insert_trade(trade: dict[str, Any]) -> int:
    trade.setdefault("is_paper", 1)
    cols = list(trade.keys())
    placeholders = ",".join("?" * len(cols))
    with cursor() as conn:
        cur = conn.execute(
            f"INSERT INTO trades ({','.join(cols)}) VALUES ({placeholders})",
            tuple(trade[c] for c in cols),
        )
        return int(cur.lastrowid)


def update_trade(trade_id: int, fields: dict[str, Any]) -> None:
    sets = ",".join(f"{k}=?" for k in fields)
    with cursor() as conn:
        conn.execute(
            f"UPDATE trades SET {sets} WHERE id=?",
            (*fields.values(), trade_id),
        )


def snapshot_equity(balance_gbp: float, open_pnl_gbp: float) -> None:
    with cursor() as conn:
        conn.execute(
            "INSERT INTO equity (ts, balance_gbp, open_pnl_gbp, total_equity_gbp) VALUES (?, ?, ?, ?)",
            (_now(), balance_gbp, open_pnl_gbp, balance_gbp + open_pnl_gbp),
        )


def set_state(key: str, value: Any) -> None:
    val = json.dumps(value)
    with cursor() as conn:
        conn.execute(
            "INSERT INTO engine_state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, val),
        )


def get_state(key: str, default: Any = None) -> Any:
    with cursor() as conn:
        row = conn.execute(
            "SELECT value FROM engine_state WHERE key=?", (key,)
        ).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return row["value"]


# --- reads ---
def df(query: str, params: tuple = ()) -> pd.DataFrame:
    with cursor() as conn:
        return pd.read_sql_query(query, conn, params=params)


def open_trades() -> pd.DataFrame:
    return df("SELECT * FROM trades WHERE status='OPEN' ORDER BY entry_time DESC")


def closed_trades() -> pd.DataFrame:
    return df("SELECT * FROM trades WHERE status='CLOSED' ORDER BY exit_time DESC")


def recent_scans(limit: int = 200) -> pd.DataFrame:
    return df("SELECT * FROM scans ORDER BY id DESC LIMIT ?", (limit,))


def equity_curve() -> pd.DataFrame:
    return df("SELECT ts, total_equity_gbp, balance_gbp FROM equity ORDER BY id ASC")
