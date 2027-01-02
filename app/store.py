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
CREATE TABLE IF NOT EXISTS flow_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  market TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL, direction TEXT NOT NULL,
  ts INTEGER NOT NULL, price REAL, chased INTEGER NOT NULL DEFAULT 0,
  reasons TEXT NOT NULL, metrics TEXT NOT NULL,
  price_4h REAL, price_24h REAL, max_up_pct REAL, max_down_pct REAL,
  done INTEGER NOT NULL DEFAULT 0, notified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_flow_market ON flow_events(market, kind, ts);
CREATE TABLE IF NOT EXISTS market_status (
  market TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at INTEGER NOT NULL
);
"""

LOCKED = ("uid", "market", "strategy", "strategy_version", "direction", "tf", "source",
          "bar_ts", "bar_close_ts", "detected_at", "mode", "entry", "stop", "tp1", "tp2",
          "tp3", "exit_plan", "max_hold_bars", "reasons", "params", "costs")
OUTCOME = ("status", "tp1_hit", "best_tp", "exit_ts", "exit_reason", "gross_r", "net_r",
           "cost_r", "ambiguous", "bars_held", "updated_at")


MAX_STOP_PCT_HIDE = 10.0   # 止損 > 10% 的舊訊號：不算訊號，任何列表與統計都不出現


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.execute("PRAGMA journal_mode=WAL")

    hidden_strategies: set = set()
    hidden_record = None   # 可選：訊號 → 是否隱藏（停用策略的舊紀錄）；include_hidden=True 時不套用

    def _all(self, sql: str, args=()) -> list:
        """Locked read: the shared connection is used from several threads."""
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def _one(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    # ---------------------------------------------------------- meta
    def get_meta(self, key: str) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key=?", (key,))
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
        rows = self._all(
            "SELECT ts,open,high,low,close,volume FROM candles WHERE source=? AND market=? "
            "AND tf=? ORDER BY ts DESC LIMIT ?", (source, market, tf, limit))
        return [Candle(r[0], r[1], r[2], r[3], r[4], r[5]) for r in reversed(rows)]

    def count_candles(self, source: str, market: str, tf: str) -> int:
        return self._one("SELECT COUNT(*) FROM candles WHERE source=? AND market=? "
                         "AND tf=?", (source, market, tf))[0]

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
                mode: str | None = None, status: str | None = None, include_hidden: bool = False) -> list[dict]:
        q, args = "SELECT * FROM signals WHERE 1=1", []
        for col, val in (("market", market), ("strategy", strategy), ("mode", mode),
                         ("status", status)):
            if val:
                q += f" AND {col}=?"
                args.append(val)
        q += " ORDER BY bar_ts DESC, id DESC"
        rows = [self._row(r) for r in self._all(q, args) if include_hidden or r["strategy"] not in self.hidden_strategies
                and not (r["entry"] and abs(r["entry"] - r["stop"]) / r["entry"] * 100 > MAX_STOP_PCT_HIDE)]
        if include_hidden:
            return rows
        if self.hidden_record is not None:
            rows = [x for x in rows if not self.hidden_record(x)]
        # 雷達小幣（v0.4.165）：還在檢查或沒通過小幣條件的不算訊號，不顯示
        rows = [x for x in rows if not ((x.get("params") or {}).get("radar_gate") and not (x.get("params") or {}).get("radar_pass"))]
        # 評分門檻策略：等待確認中或沒過門檻的訊號不算訊號，不顯示
        return [x for x in rows if not ((x.get("params") or {}).get("wb_gate") and not (x.get("params") or {}).get("wb_pass"))]

    def deleted_uids(self) -> set:
        return set(json.loads(self.get_meta("deleted_uids") or "[]"))

    def delete_signals(self, ids: list[int]) -> int:
        """使用者要求刪除的訊號：從資料庫移除，uid 記進黑名單，引擎不會再補回來。"""
        if not ids:
            return 0
        with self.lock, self.conn:
            rows = self.conn.execute(f"SELECT uid FROM signals WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
            gone = self.deleted_uids() | {r["uid"] for r in rows}
            self.conn.execute(f"DELETE FROM signals WHERE id IN ({','.join('?' * len(ids))})", ids)
            self.conn.execute("INSERT INTO meta VALUES('deleted_uids',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                              (json.dumps(sorted(gone)),))
        return len(rows)

    def update_entry(self, signal_id: int, entry: float) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE signals SET entry=? WHERE id=?", (entry, signal_id))

    def set_params(self, signal_id: int, params: dict) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE signals SET params=? WHERE id=?", (json.dumps(params, ensure_ascii=False), signal_id))

    def signal(self, signal_id: int) -> dict | None:
        r = self._one("SELECT * FROM signals WHERE id=?", (signal_id,))
        return self._row(r) if r else None

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = dict(r)
        for k in ("reasons", "params", "costs"):
            d[k] = json.loads(d[k])
        d["tp1_hit"] = bool(d["tp1_hit"])
        d["ambiguous"] = bool(d["ambiguous"])
        return d

    # ---------------------------------------------------------- flow events
    def insert_flow(self, market: str, ev: dict, metrics: dict, ts: int, cooldown: int) -> int | None:
        with self.lock, self.conn:
            last = self.conn.execute("SELECT MAX(ts) FROM flow_events WHERE market=? AND kind=?",
                                     (market, ev["kind"])).fetchone()[0]
            if last is not None and ts - last < cooldown:
                return None
            cur = self.conn.execute(
                "INSERT INTO flow_events(market,kind,label,direction,ts,price,chased,reasons,metrics) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (market, ev["kind"], ev["label"], ev["direction"], ts, ev.get("price"),
                 int(ev.get("chased", False)), json.dumps(ev["reasons"], ensure_ascii=False),
                 json.dumps(metrics, ensure_ascii=False)))
            return cur.lastrowid

    def flows(self, market: str | None = None, limit: int = 50, pending_only: bool = False) -> list[dict]:
        q, args = "SELECT * FROM flow_events WHERE 1=1", []
        if market:
            q += " AND market=?"
            args.append(market)
        if pending_only:
            q += " AND done=0"
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        out = []
        for r in self._all(q, args):
            d = dict(r)
            d["reasons"], d["metrics"] = json.loads(d["reasons"]), json.loads(d["metrics"])
            d["chased"] = bool(d["chased"])
            out.append(d)
        return out

    def update_flow_outcome(self, fid: int, data: dict) -> None:
        keys = [k for k in ("price_4h", "price_24h", "max_up_pct", "max_down_pct", "done") if k in data]
        with self.lock, self.conn:
            self.conn.execute(f"UPDATE flow_events SET {','.join(k + '=?' for k in keys)} WHERE id=?",
                              (*[data[k] for k in keys], fid))

    def mark_flow_notified(self, fid: int, value: int) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE flow_events SET notified=? WHERE id=?", (value, fid))

    def backtest_report(self) -> dict | None:
        raw = self.get_meta("backtest_report")
        return json.loads(raw) if raw else None

    # ---------------------------------------------------------- market status
    def set_market_status(self, market: str, data: dict, now: int) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT INTO market_status VALUES(?,?,?) ON CONFLICT(market) DO UPDATE SET "
                "data=excluded.data, updated_at=excluded.updated_at",
                (market, json.dumps(data, ensure_ascii=False), now))

    def market_status(self) -> dict[str, dict]:
        rows = self._all("SELECT market,data,updated_at FROM market_status")
        return {r["market"]: {**json.loads(r["data"]), "updated_at": r["updated_at"]}
                for r in rows}
