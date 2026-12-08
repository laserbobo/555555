"""SQLite 儲存。訊號的「發布欄位」寫入後不再修改，只更新結果欄位。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from typing import Any, Iterable

from app.indicators import Candle

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
  source TEXT NOT NULL, market TEXT NOT NULL, tf TEXT NOT NULL, ts INTEGER NOT NULL,
  open REAL, high REAL, low REAL, close REAL, volume REAL,
  PRIMARY KEY (source, market, tf, ts)
);
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid TEXT NOT NULL UNIQUE,
  market TEXT NOT NULL, strategy TEXT NOT NULL, strategy_version TEXT NOT NULL,
  direction TEXT NOT NULL, tf TEXT NOT NULL, source TEXT NOT NULL,
  bar_ts INTEGER NOT NULL, bar_close_ts INTEGER NOT NULL,
  detected_at INTEGER NOT NULL, mode TEXT NOT NULL,
  entry REAL NOT NULL, stop REAL NOT NULL, tp1 REAL NOT NULL, tp2 REAL, tp3 REAL,
  exit_plan TEXT NOT NULL, max_hold_bars INTEGER NOT NULL,
  reasons TEXT NOT NULL, params TEXT NOT NULL, costs TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'OPEN', tp1_hit INTEGER NOT NULL DEFAULT 0,
  best_tp INTEGER NOT NULL DEFAULT 0, exit_ts INTEGER, exit_reason TEXT,
  gross_r REAL, net_r REAL, cost_r REAL, ambiguous INTEGER NOT NULL DEFAULT 0,
  bars_held INTEGER NOT NULL DEFAULT 0, notified INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER
);
CREATE INDEX IF NOT EXISTS ix_signals_market ON signals(market, strategy, bar_ts);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS market_status (
  market TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at INTEGER NOT NULL
);
"""

LOCKED = ("uid", "market", "strategy", "strategy_version", "direction", "tf", "source",
          "bar_ts", "bar_close_ts", "detected_at", "mode", "entry", "stop", "tp1", "tp2",
          "tp3", "exit_plan", "max_hold_bars", "reasons", "params", "costs")
OUTCOME = ("status", "tp1_hit", "best_tp", "exit_ts", "exit_reason", "gross_r", "net_r",
           "cost_r", "ambiguous", "bars_held", "updated_at")


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.execute("PRAGMA journal_mode=WAL")

    # ---------------------------------------------------------- meta
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def meta_default(self, key: str, value: str) -> str:
        with self.lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (key, value))
        return self.get_meta(key)  # type: ignore[return-value]

    # ---------------------------------------------------------- candles
    def upsert_candles(self, source: str, market: str, tf: str, candles: Iterable[Candle]) -> None:
        rows = [(source, market, tf, c.ts, c.open, c.high, c.low, c.close, c.volume)
                for c in candles]
        with self.lock, self.conn:
            self.conn.executemany(
                "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(source,market,tf,ts) "
                "DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low, "
                "close=excluded.close, volume=excluded.volume", rows)

    def load_candles(self, source: str, market: str, tf: str, limit: int) -> list[Candle]:
        rows = self.conn.execute(
            "SELECT ts,open,high,low,close,volume FROM candles WHERE source=? AND market=? "
            "AND tf=? ORDER BY ts DESC LIMIT ?", (source, market, tf, limit)).fetchall()
        return [Candle(r[0], r[1], r[2], r[3], r[4], r[5]) for r in reversed(rows)]

    def count_candles(self, source: str, market: str, tf: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM candles WHERE source=? AND market=? "
                                 "AND tf=?", (source, market, tf)).fetchone()[0]

    # ---------------------------------------------------------- signals
    def insert_signal(self, row: dict[str, Any]) -> int | None:
        data = {k: row[k] for k in LOCKED}
        for k in ("reasons", "params", "costs"):
            if not isinstance(data[k], str):
                data[k] = json.dumps(data[k], ensure_ascii=False, sort_keys=True)
        cols = ",".join(data)
        marks = ",".join("?" * len(data))
        with self.lock, self.conn:
            cur = self.conn.execute(f"INSERT OR IGNORE INTO signals({cols}) VALUES({marks})",
                                    tuple(data.values()))
            return cur.lastrowid if cur.rowcount else None

    def update_outcome(self, signal_id: int, outcome: dict[str, Any]) -> None:
        data = {k: outcome[k] for k in OUTCOME if k in outcome}
        sets = ",".join(f"{k}=?" for k in data)
        with self.lock, self.conn:
            self.conn.execute(f"UPDATE signals SET {sets} WHERE id=?",
                              (*data.values(), signal_id))

    def mark_notified(self, signal_id: int, value: int) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE signals SET notified=? WHERE id=?", (value, signal_id))

    def signals(self, market: str | None = None, strategy: str | None = None,
                mode: str | None = None, status: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM signals WHERE 1=1", []
        for col, val in (("market", market), ("strategy", strategy), ("mode", mode),
                         ("status", status)):
            if val:
                q += f" AND {col}=?"
                args.append(val)
        q += " ORDER BY bar_ts DESC, id DESC"
        return [self._row(r) for r in self.conn.execute(q, args).fetchall()]

    def signal(self, signal_id: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM signals WHERE id=?", (signal_id,)).fetchone()
        return self._row(r) if r else None

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = dict(r)
        for k in ("reasons", "params", "costs"):
            d[k] = json.loads(d[k])
        d["tp1_hit"] = bool(d["tp1_hit"])
        d["ambiguous"] = bool(d["ambiguous"])
        return d

    # ---------------------------------------------------------- market status
    def set_market_status(self, market: str, data: dict, now: int) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT INTO market_status VALUES(?,?,?) ON CONFLICT(market) DO UPDATE SET "
                "data=excluded.data, updated_at=excluded.updated_at",
                (market, json.dumps(data, ensure_ascii=False), now))

    def market_status(self) -> dict[str, dict]:
        rows = self.conn.execute("SELECT market,data,updated_at FROM market_status").fetchall()
        return {r["market"]: {**json.loads(r["data"]), "updated_at": r["updated_at"]}
                for r in rows}
