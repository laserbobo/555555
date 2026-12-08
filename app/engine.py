"""掃描流程：抓行情（含備援）→ 只用已收盤 K 線 → 偵測訊號 → 鎖定發布 → 事後評分 → 選擇性播報。"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from app.config import Settings
from app.grading import grade
from app.indicators import Candle
from app.markets import MARKETS, Market
from app.sources.base import TF_SECONDS, Source, SourceError
from app.store import Store
from app.strategies import STRATEGIES, Signal

log = logging.getLogger("engine")

MIN_BARS = 700          # EMA676 需要足夠暖機
LATE_GRACE_SEC = 900    # 收盤後 15 分鐘內偵測到才算「即時」


def closed_only(candles: list[Candle], tf_sec: int, now: int) -> list[Candle]:
    return [c for c in candles if c.ts + tf_sec <= now]


def count_gaps(candles: list[Candle], tf_sec: int) -> int:
    return sum(1 for a, b in zip(candles, candles[1:]) if b.ts - a.ts != tf_sec)


class Engine:
    def __init__(self, settings: Settings, store: Store, sources: dict[str, Source],
                 notifier: Callable[[dict, dict], Any] | None = None,
                 now_fn: Callable[[], float] = time.time):
        self.s = settings
        self.store = store
        self.sources = sources
        self.notifier = notifier
        self.now_fn = now_fn
        self.tf = settings.timeframe
        self.tf_sec = TF_SECONDS[self.tf]

    # ------------------------------------------------------------ data
    async def _fetch(self, market: Market) -> tuple[str | None, list[Candle], list[str]]:
        """依設定順序嘗試來源；優先沿用上次成功的來源，避免混用不同交易所的序列。"""
        errors: list[str] = []
        status = self.store.market_status().get(market.key, {})
        order = [s for s in self.s.sources if s in self.sources and s in market.symbols]
        if status.get("source") in order:
            order.remove(status["source"])
            order.insert(0, status["source"])
        for name in order:
            src = self.sources[name]
            symbol = market.symbols[name]
            have = self.store.count_candles(name, market.key, self.tf)
            limit = 50 if have >= MIN_BARS else self.s.history_bars
            try:
                fresh = await src.fetch_klines(symbol, self.tf, limit)
            except SourceError as e:
                errors.append(f"{name}：{e}")
                continue
            if not fresh:
                errors.append(f"{name}：沒有資料")
                continue
            self.store.upsert_candles(name, market.key, self.tf, fresh)
            return name, self.store.load_candles(name, market.key, self.tf,
                                                 self.s.history_bars), errors
        return None, [], errors

    # ------------------------------------------------------------ scan
    async def scan_market(self, market: Market) -> dict:
        now = int(self.now_fn())
        live_since = int(self.store.meta_default("live_since", str(now)))
        source, candles, errors = await self._fetch(market)
        status: dict[str, Any] = {"market": market.key, "source": source, "errors": errors,
                                  "checked_at": now}
        if source is None:
            status["state"] = "NO_DATA"
            self.store.set_market_status(market.key, {**self.store.market_status().get(
                market.key, {}), **status}, now)
            return status
        bars = closed_only(candles, self.tf_sec, now)
        last_close = bars[-1].ts + self.tf_sec if bars else None
        stale = last_close is None or now - last_close > 2 * self.tf_sec
        status.update({"bars": len(bars), "gaps": count_gaps(bars, self.tf_sec),
                       "last_bar_close": last_close,
                       "state": "STALE" if stale else ("WARMUP" if len(bars) < MIN_BARS else "OK")})
        try:
            status["ticker"] = await self.sources[source].fetch_ticker(market.symbols[source])
        except (SourceError, KeyError, ValueError) as e:
            status["ticker"] = None
            errors.append(f"{source} 報價：{e}")
        if len(bars) >= MIN_BARS:
            self._process(market, source, bars, now, live_since, allow_live=not stale)
        self.store.set_market_status(market.key, status, now)
        return status

    def _process(self, market: Market, source: str, bars: list[Candle], now: int,
                 live_since: int, allow_live: bool) -> None:
        index = {c.ts: i for i, c in enumerate(bars)}
        for strat, detect in STRATEGIES.items():
            existing = self.store.signals(market=market.key, strategy=strat)
            for sig in detect(bars):
                if sig.bar_index < MIN_BARS - 1:
                    continue
                bar_close = sig.bar_ts + self.tf_sec
                uid = f"{market.key}:{strat}:{sig.strategy_version}:{sig.direction}:{sig.bar_ts}"
                if any(e["uid"] == uid for e in existing):
                    continue
                if self._blocked(existing, bar_close):
                    continue  # 同市場同策略已有尚未出場的訊號，一次只持有一筆
                if bar_close < live_since:
                    mode = "backtest"
                elif not allow_live:
                    continue
                else:
                    mode = "live" if now - bar_close <= LATE_GRACE_SEC else "late"
                row = self._row(market, source, sig, bar_close, now, mode, uid)
                new_id = self.store.insert_signal(row)
                if new_id is None:
                    continue
                stored = self.store.signal(new_id)
                existing.append(stored)  # type: ignore[arg-type]
                self._grade(stored, bars, index, now)  # type: ignore[arg-type]
                existing[-1] = self.store.signal(new_id)  # type: ignore[assignment]
                if mode == "live" and self.notifier is not None:
                    self.notifier(self.store.signal(new_id), {"market": market})  # type: ignore[arg-type]
            for e in self.store.signals(market=market.key, strategy=strat, status="OPEN"):
                if e["source"] == source:
                    self._grade(e, bars, index, now)

    @staticmethod
    def _blocked(existing: list[dict], bar_close: int) -> bool:
        for e in existing:
            if e["bar_close_ts"] <= bar_close and (e["exit_ts"] is None or e["exit_ts"] > bar_close):
                return True
        return False

    def _row(self, market: Market, source: str, sig: Signal, bar_close: int, now: int,
             mode: str, uid: str) -> dict:
        return {"uid": uid, "market": market.key, "strategy": sig.strategy,
                "strategy_version": sig.strategy_version, "direction": sig.direction,
                "tf": self.tf, "source": source, "bar_ts": sig.bar_ts,
                "bar_close_ts": bar_close, "detected_at": now, "mode": mode,
                "entry": sig.entry, "stop": sig.stop, "tp1": sig.tp1, "tp2": sig.tp2,
                "tp3": sig.tp3, "exit_plan": sig.exit_plan, "max_hold_bars": sig.max_hold_bars,
                "reasons": sig.reasons, "params": sig.params, "costs": self.s.costs.snapshot()}

    def _grade(self, sig: dict, bars: list[Candle], index: dict[int, int], now: int) -> None:
        i = index.get(sig["bar_ts"])
        if i is None:
            return
        o = grade(sig["direction"], sig["entry"], sig["stop"], sig["tp1"], sig["tp2"],
                  sig["tp3"], sig["exit_plan"], sig["max_hold_bars"], bars[i + 1:],
                  self.tf_sec, self.s.costs)
        self.store.update_outcome(sig["id"], {
            "status": o.status, "tp1_hit": int(o.tp1_hit), "best_tp": o.best_tp,
            "exit_ts": o.exit_ts, "exit_reason": o.exit_reason, "gross_r": o.gross_r,
            "net_r": o.net_r, "cost_r": o.cost_r, "ambiguous": int(o.ambiguous),
            "bars_held": o.bars_held, "updated_at": now})

    async def scan_all(self) -> list[dict]:
        out = []
        for m in MARKETS:
            try:
                out.append(await self.scan_market(m))
            except Exception as e:  # noqa: BLE001 — 單一市場失敗不影響其他市場
                log.exception("scan %s failed", m.key)
                out.append({"market": m.key, "state": "ERROR", "errors": [repr(e)]})
        self.store.set_meta("last_scan", str(int(self.now_fn())))
        return out
