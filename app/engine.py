"""掃描流程：抓行情（含備援）→ 只用已收盤 K 線 → 偵測訊號 → 鎖定發布 → 事後評分 → 選擇性播報。"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable

from app.config import Settings
from app.grading import RADAR_EXIT_PLAN, grade
from app.indicators import Candle
from app.markets import MARKETS, MARKET_BY_KEY, RETIRED, RETIRED_BY_KEY, SIGNAL_OFF, Market, set_radar_markets
from app.sources.base import TF_SECONDS, Source, SourceError
from app.flows import COOLDOWN_SEC, detect_events
from app.studies import volflat
from app.state import LIVE_GATES, MAX_STOP_PCT, grade_in, grade_signal, market_state
from app.store import Store
from app.strategies import FIVE_BAR_MARKETS, detect_five_bar, five_bar_state, EXIT_FLAGS, LIVE_1H, RADAR_DIRECTION, STRATEGIES, WB_GATES, Signal, off_strategies

log = logging.getLogger("engine")

MIN_BARS = 700          # EMA676 需要足夠暖機
HISTORY_1H = 1500       # 1 小時策略保留的 K 線數
LATE_GRACE_SEC = 900    # 收盤後 15 分鐘內偵測到才算「即時」


def closed_only(candles: list[Candle], tf_sec: int, now: int) -> list[Candle]:
    return [c for c in candles if c.ts + tf_sec <= now]


def forming_bar(candles: list[Candle], closed: list[Candle], tf_sec: int, now: int) -> Candle | None:
    """緊接在最後一根已收盤 K 線之後、還沒收完的那根（沒有就 None）。只拿來檢查止盈／止損是否已碰到。"""
    if not closed:
        return None
    nxt = closed[-1].ts + tf_sec
    for c in candles:
        if c.ts == nxt and c.ts <= now < c.ts + tf_sec:
            return c
    return None


INTRABAR_EXITS = ("STOP", "TP", "BE")  # 碰到價位就成立的出場；RULE（看收盤）與 TIMEOUT 一律等收盤


def count_gaps(candles: list[Candle], tf_sec: int) -> int:
    return sum(1 for a, b in zip(candles, candles[1:]) if b.ts - a.ts != tf_sec)


class Engine:
    def __init__(self, settings: Settings, store: Store, sources: dict[str, Source],
                 notifier: Callable[[dict, dict], Any] | None = None,
                 flow_fetcher: Callable[[str], Any] | None = None,
                 flow_notifier: Callable[[dict, Market], Any] | None = None,
                 liq_fetcher: Callable[[str], Any] | None = None,
                 mtf_fetcher: Callable[[str, str, int], Any] | None = None,
                 cvd_fetcher: Callable[[str, str, int], Any] | None = None,
                 executor: Callable[[dict, dict], Any] | None = None,
                 radar_gate: Callable[[dict, str], Awaitable[tuple[str | None, bool]]] | None = None,
                 now_fn: Callable[[], float] = time.time):
        self.s = settings
        self.store = store
        self.sources = sources
        self.notifier = notifier
        self.flow_fetcher = flow_fetcher
        self.flow_notifier = flow_notifier
        self.liq_fetcher = liq_fetcher
        self.mtf_fetcher = mtf_fetcher
        self.cvd_fetcher = cvd_fetcher
        self.executor = executor   # 幣安自動下單（app/trader.py）；和開單通知同一時間、同一批訊號
        self.radar_gate = radar_gate   # 雷達小幣的完整條件（Trader.radar_gate）；沒有就一律不開（v0.4.165）
        self._notify_queue: list[tuple[int, Market]] = []
        self.now_fn = now_fn
        # 同一時間只掃一個市場：排程掃描與「現價碰到價位就立刻重掃」（watch_exits）不會同時改同一筆單
        self.scan_lock = asyncio.Lock()
        self._exit_rescan_at: dict[str, float] = {}
        self._five_done: dict[str, int] = {}   # 五柱共振：市場 → 已判斷過的 4H 收盤
        self.tf = settings.timeframe
        self.tf_sec = TF_SECONDS[self.tf]

    # ------------------------------------------------------------ data
    async def _fetch(self, market: Market, tf: str | None = None,
                     history: int | None = None) -> tuple[str | None, list[Candle], list[str]]:
        """依設定順序嘗試來源；優先沿用上次成功的來源，避免混用不同交易所的序列。"""
        tf = tf or self.tf
        history = history or self.s.history_bars
        errors: list[str] = []
        status = self.store.market_status().get(market.key, {})
        order = [s for s in self.s.sources if s in self.sources and s in market.symbols]
        if status.get("source") in order:
            order.remove(status["source"])
            order.insert(0, status["source"])
        for name in order:
            src = self.sources[name]
            symbol = market.symbols[name]
            have = self.store.count_candles(name, market.key, tf)
            limit = 50 if have >= MIN_BARS else history
            try:
                fresh = await src.fetch_klines(symbol, tf, limit)
            except SourceError as e:
                errors.append(f"{name}：{e}")
                continue
            if not fresh:
                errors.append(f"{name}：沒有資料")
                continue
            self.store.upsert_candles(name, market.key, tf, fresh)
            return name, self.store.load_candles(name, market.key, tf, history), errors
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
        if market.kind == "chart":
            # 使用者 2026-12-13：黃金、原油只留報價列與圖表；不跑策略、不做資金異動事件、不通知、不開模擬單
            self.store.set_market_status(market.key, status, now)
            return status
        if len(bars) >= MIN_BARS:
            five = await self._five_bar_data(market, source, bars, now)
            self._process(market, source, bars, now, live_since, allow_live=not stale,
                          strategies={**STRATEGIES, "five_bar": lambda b: detect_five_bar(b, *five)} if five else None,
                          forming=forming_bar(candles, bars, self.tf_sec, now))
        if market.kind == "retired":
            # 已移出主幣（2026-12-20 ZEC）：上面只把還在進行中的單追蹤到出場；1H 進行中的單另外追蹤
            if LIVE_1H and any(e["tf"] == "1h" for e in self.store.signals(market=market.key, status="OPEN", include_hidden=True)):
                s1, c1, _ = await self._fetch(market, "1h", HISTORY_1H)
                if s1:
                    b1 = closed_only(c1, TF_SECONDS["1h"], now)
                    if len(b1) >= MIN_BARS:
                        self._process(market, s1, b1, now, live_since, allow_live=False, tf="1h",
                                      strategies=LIVE_1H, forming=forming_bar(c1, b1, TF_SECONDS["1h"], now))
            return status
        await self._attach_and_flush(market, now)
        try:
            await self._wb_confirm(market, source, bars, now)
        except Exception:  # noqa: BLE001
            log.exception("wb confirm %s", market.key)
        # 1 小時策略（ADX＋隨機 RSI）：只跑固定與自選市場（雷達幣不跑，省流量與記憶體）
        if LIVE_1H and market.kind != "radar":
            try:
                s1, c1, e1 = await self._fetch(market, "1h", HISTORY_1H)
                if s1:
                    b1 = closed_only(c1, TF_SECONDS["1h"], now)
                    stale1 = not b1 or now - (b1[-1].ts + 3600) > 7200
                    if len(b1) >= MIN_BARS:
                        self._process(market, s1, b1, now, live_since, allow_live=not stale1,
                                      tf="1h", strategies=LIVE_1H,
                                      forming=forming_bar(c1, b1, TF_SECONDS["1h"], now))
                else:
                    errors.extend(e1)
            except Exception:  # noqa: BLE001
                log.exception("1h scan %s", market.key)
            await self._attach_and_flush(market, now)
        recent = [s for s in self.store.signals(market=market.key)
                  if s["source"] == source and s["bar_ts"] >= (bars[-1].ts - self.tf_sec if bars else 0)]
        try:
            status["panel"] = market_state(bars, [] if market.key in SIGNAL_OFF else recent, self.tf_sec)
            if market.key in SIGNAL_OFF:
                pn = status["panel"]
                pn["headline"] = (pn.get("headline") or pn["status"]).replace("，等進場訊號", "")
                for d in pn["doors"]:
                    if d["name"].startswith("門 4"):
                        d["text"] = "只看盤，不發訊號"
        except Exception as e:  # noqa: BLE001
            log.exception("state %s", market.key)
            status["panel"] = {"status": "錯誤", "doors": [], "quality": {}, "error": repr(e)}
        status["flow"] = await self._flow(market, status.get("ticker"), now)
        self._flow_outcomes(market, bars)
        # R011：放量不漲（I-033）與爆倉密集帶估算（I-034）只作顯示，不影響通知與模擬單
        try:
            status["volflat"] = volflat(bars)
        except Exception:  # noqa: BLE001
            log.exception("volflat %s", market.key)
        status["liq"] = await self._liq(market, now)
        self.store.set_market_status(market.key, status, now)
        return status

    async def _liq(self, market: Market, now: int) -> dict | None:
        """爆倉密集帶估算：每小時算一次（固定與自選市場；雷達幣不算，省流量）。"""
        old = (self.store.market_status().get(market.key) or {}).get("liq")
        if self.liq_fetcher is None or "binance" not in market.symbols or market.kind == "radar":
            return None
        if old and now - old.get("at", 0) < 3600:
            return old
        try:
            snap = await self.liq_fetcher(market.symbols["binance"])
        except Exception as e:  # noqa: BLE001
            log.warning("liq %s: %s", market.key, e)
            return old
        if snap:
            snap["at"] = now
        return snap or old

    async def _flow(self, market: Market, ticker: dict | None, now: int) -> dict:
        if self.flow_fetcher is None or "binance" not in market.symbols:
            return {"available": False, "note": "示範模式或無資料來源，不顯示資金數據"}
        try:
            flow = await self.flow_fetcher(market.symbols["binance"])
        except Exception as e:  # noqa: BLE001
            return {"available": False, "note": f"資金數據取得失敗：{e}"}
        flow["available"] = any(k in flow for k in ("oi_3h", "funding_3d", "retail_ls"))
        price = (ticker or {}).get("price")
        chg = (ticker or {}).get("change_24h_pct")
        if flow["available"] and price is not None:
            for ev in detect_events(market.group, flow, price, chg):
                fid = self.store.insert_flow(market.key, ev, {k: v for k, v in flow.items()
                                                              if k not in ("errors",)}, now, COOLDOWN_SEC)
                if fid and self.flow_notifier is not None:
                    self.flow_notifier({**ev, "id": fid, "ts": now}, market)
        return flow

    def _flow_outcomes(self, market: Market, bars: list[Candle]) -> None:
        """異動後 4 小時、24 小時的價格表現（以 4H K 線收盤計，最大漲跌以期間高低點計）。"""
        if not bars:
            return
        for ev in self.store.flows(market=market.key, pending_only=True, limit=200):
            if not ev["price"]:
                continue
            after = [c for c in bars if c.ts >= ev["ts"]]
            data: dict[str, Any] = {}
            if after:
                data["price_4h"] = after[0].close
            within = [c for c in after if c.ts < ev["ts"] + 86400]
            if within:
                data["max_up_pct"] = (max(c.high for c in within) / ev["price"] - 1) * 100
                data["max_down_pct"] = (min(c.low for c in within) / ev["price"] - 1) * 100
            if len(within) >= 6:
                data["price_24h"] = within[5].close
                data["done"] = 1
            if data:
                self.store.update_flow_outcome(ev["id"], data)

    async def _five_bar_data(self, market: Market, source: str, bars: list[Candle],
                             now: int) -> tuple[list[Candle], list[Candle]] | None:
        """五柱共振（LINK、ETH）要用的 15 分與日線 K 線；只在 4H 剛收盤的 15 分鐘內抓，每根 4H 判斷成功一次就不再抓。
        和 4H 用同一個來源。抓不到或還沒更新到這根收盤就回 None，下一輪再試，不影響其他策略。"""
        close = bars[-1].ts + self.tf_sec
        if market.kind != "core" or market.key not in FIVE_BAR_MARKETS or self.tf != "4h" \
                or now - close > LATE_GRACE_SEC or self._five_done.get(market.key) == close:
            return None
        try:
            src, symbol = self.sources[source], market.symbols[source]
            m15 = await src.fetch_klines(symbol, "15m", 1500)
            d1 = await src.fetch_klines(symbol, "1d", 400)
        except Exception as e:  # noqa: BLE001
            log.warning("five bar data %s: %s", market.key, e)
            return None
        if five_bar_state(bars, m15, d1, close) is None or five_bar_state(bars, m15, d1, close - self.tf_sec) is None:
            log.warning("five bar data %s: K 線不足或還沒更新", market.key)
            return None
        self._five_done[market.key] = close
        return m15, d1

    def _process(self, market: Market, source: str, bars: list[Candle], now: int,
                 live_since: int, allow_live: bool, tf: str | None = None,
                 strategies: dict | None = None, forming: Candle | None = None) -> None:
        tf = tf or self.tf
        tf_sec = TF_SECONDS[tf]
        index = {c.ts: i for i, c in enumerate(bars)}
        for strat, detect in (strategies or STRATEGIES).items():
            flags = EXIT_FLAGS[strat](bars) if strat in EXIT_FLAGS else None
            existing = self.store.signals(market=market.key, strategy=strat, include_hidden=True)
            # 新加入的市場或策略：從第一次掃描起才算「即時」，之前的歷史一律當回測（不產生大量遲到訊號）
            since_key = f"since:{market.key}:{strat}"
            default = live_since if existing else now - LATE_GRACE_SEC
            since = max(live_since, int(self.store.meta_default(since_key, str(default))))
            deleted = self.store.deleted_uids()
            # 已移出主幣、只留看板（SIGNAL_OFF）、主幣或雷達小幣停用的策略：不產生新訊號，只把進行中的單追蹤到出場
            no_new = market.kind == "retired" or market.key in SIGNAL_OFF or strat in off_strategies(market.kind, market.key)
            for sig in (() if no_new else detect(bars)):
                if sig.bar_index < MIN_BARS - 1:
                    continue
                if market.kind == "radar" and sig.direction != RADAR_DIRECTION:
                    continue   # 使用者 2026-12-31：雷達小幣只做空，做多不記錄
                if market.kind == "radar" and sig.exit_plan == "half_tp1_trail":
                    sig.exit_plan = RADAR_EXIT_PLAN   # 使用者 2026-12-31「改70吧」：TP1 出 70%，其餘 30% 保本後照原規則
                    sig.reasons = [r.replace("1R 出一半", "1R 出 70%") for r in sig.reasons]
                bar_close = sig.bar_ts + tf_sec
                uid = f"{market.key}:{strat}:{sig.strategy_version}:{sig.direction}:{sig.bar_ts}"
                if any(e["uid"] == uid for e in existing) or uid in deleted:
                    continue
                if sig.entry and abs(sig.entry - sig.stop) / sig.entry * 100 > MAX_STOP_PCT:
                    continue  # 使用者 2026-12-09：止損 > 10% 不算訊號，不記錄、不追蹤、不顯示
                if self._blocked(existing, bar_close):
                    continue  # 同市場同策略已有尚未出場的訊號，一次只持有一筆
                if bar_close < since:
                    mode = "backtest"
                elif not allow_live:
                    continue
                else:
                    mode = "live" if now - bar_close <= LATE_GRACE_SEC else "late"
                if mode in ("live", "late"):
                    # 發布當下檢查「門 3 關鍵位」，位置不佳的訊號照發但降級標示（不冒充完整機會）
                    g = grade_signal(bars[: sig.bar_index + 1], sig.direction, strat,
                                     (sig.params or {}).get("break_level"), sig=sig)
                    paper, why = self._paper_rule(market, strat, g["grade"], sig)
                    if mode == "late" and paper:
                        # 使用者 2026-12-11：遲到（收盤後超過 15 分鐘才偵測到）不開模擬單、不算績效、不通知
                        paper, why = False, "觀察：遲到（偵測晚於收盤 15 分鐘），不開模擬單"
                    trial = paper and why.startswith("試驗組")
                    radar_paper = paper and market.kind == "radar"
                    checks = self._checks(market, strat, sig, bars, g, mode)
                    score = sum(1 for c in checks if c["ok"])
                    if LIVE_GATES == "v2":
                        conf = "高" if score >= 5 else "中" if score >= 3 else "低"
                    else:
                        conf = "高" if score >= 7 else "中" if score >= 5 else "低"
                    wb = self._wb_score(market, bars[: sig.bar_index + 1], sig.direction, tf)
                    sig.params = {**sig.params, **g, "wb": wb, "paper": paper, "paper_reason": why, "trial": trial, "radar_paper": radar_paper,
                                  "checks": checks, "score": score, "confidence": conf}
                    if radar_paper:
                        # v0.4.165：共振、資金流、資金費率、精度都通過才算訊號（_radar_confirm）；在那之前不顯示、不通知、不開單。
                        # 沒通過的留在資料庫追蹤到出場，期間同一個幣不再出新訊號，和回測的排單方式相同
                        sig.params.update({"radar_gate": True, "radar_pending": True, "radar_pass": False, "paper": False,
                                           "radar_paper": False, "paper_reason": "檢查小幣條件中"})
                    gate = WB_GATES.get(strat)
                    if gate is not None:
                        # 使用者 2026-12-09：這個策略要等下一根 1H 收盤、評分 ≥ gate 才通知與開模擬單；在那之前不顯示
                        sig.params.update({"wb_gate": gate, "wb_pending": True, "wb_pass": False,
                                           "paper_if_pass": paper, "paper": False,
                                           "paper_reason": f"等下一根 1H 收盤確認、評分 ≥ {gate}"})
                    sig.reasons = sig.reasons + [f"分級：{g['grade']} 級（{g['trend']}；{g['location']}）"]
                row = self._row(market, source, sig, bar_close, now, mode, uid, tf)
                new_id = self.store.insert_signal(row)
                if new_id is None:
                    continue
                stored = self.store.signal(new_id)
                existing.append(stored)  # type: ignore[arg-type]
                self._grade(stored, bars, index, now, flags, tf_sec, market, forming)  # type: ignore[arg-type]
                existing[-1] = self.store.signal(new_id)  # type: ignore[assignment]
                if mode == "live" and (self.notifier is not None or self.executor is not None) \
                        and not (sig.params or {}).get("wb_gate") and not (sig.params or {}).get("radar_gate"):
                    # 先排隊：等多周期共振附上後再推（_attach_and_flush），推不推的判斷不變
                    self._notify_queue.append((new_id, market))
            for e in self.store.signals(market=market.key, strategy=strat, status="OPEN", include_hidden=True):
                if e["source"] == source and e["tf"] == tf:
                    self._grade(e, bars, index, now, flags, tf_sec, market, forming)

    def _wb_score(self, market: Market, upto: list[Candle], direction: str, tf: str | None) -> dict | None:
        """R010 加密版評分（只試算，不影響通知與模擬單）。即時沒有下一根 1H，所以「1H 確認」一律未完成（最高 89）。"""
        if (tf or "4h") != "4h":
            return None
        try:
            from app.score import score_signal
            btc = {c.ts: c.close for c in self.store.load_candles(self._src_of("BTC"), "BTC", "4h", 600)} \
                if market.key != "BTC" else {c.ts: c.close for c in upto[-600:]}
            fl = (self.store.market_status().get(market.key) or {}).get("flow") or {}
            flow = {"funding_rate": fl.get("funding_last_8h", fl.get("funding_last")), "oi_change_24h_pct": fl.get("oi_24h"),
                    "price_change_24h_pct": (upto[-1].close / upto[-7].close - 1) if len(upto) > 7 else None,
                    "ls_ratio": fl.get("retail_ls")}
            return score_signal(upto, direction, market.key, btc, None, None, flow)
        except Exception:  # noqa: BLE001
            log.exception("wb score %s", market.key)
            return None

    async def _wb_confirm(self, market: Market, source: str, bars: list[Candle], now: int) -> None:
        """等待中的評分門檻訊號：訊號收盤後第一根 1H 收完，就用那根算 1H 確認與完整評分（含資金費率、持倉量、多空比）。
        通過 → 進場價改為那根 1H 收盤（之後才知道結果，避免偷看）、通知並依規則開模擬單；沒過 → 不顯示、不開單。"""
        pend = [x for x in self.store.signals(market=market.key, include_hidden=True)
                if (x.get("params") or {}).get("wb_pending") and now >= x["bar_close_ts"] + 3600 + 30]
        if not pend:
            return
        if market.key in SIGNAL_OFF:   # 停發訊號前就在等 1H 確認的，也不再發出
            for x in pend:
                self.store.set_params(x["id"], {**x["params"], "wb_pending": False, "wb_pass": False,
                                                "paper_reason": "觀察：這個幣已停發訊號"})
            return
        off = [x for x in pend if x["strategy"] in off_strategies(market.kind, market.key)]   # 停用前就在等確認的（超級趨勢）
        for x in off:
            self.store.set_params(x["id"], {**x["params"], "wb_pending": False, "wb_pass": False,
                                            "paper_reason": "觀察：這個策略已停用"})
        pend = [x for x in pend if x not in off]
        if not pend:
            return
        s1, c1, _ = await self._fetch(market, "1h", 400)
        if not s1:
            return
        h1 = closed_only(c1, 3600, now)
        idx = {c.ts: i for i, c in enumerate(bars)}
        for x in pend:
            p = dict(x.get("params") or {})
            k = next((i for i, c in enumerate(h1) if c.ts == x["bar_close_ts"]), None)
            if k is None:
                if now - x["bar_close_ts"] > 3 * 3600:   # 拿不到那根 1H → 放棄
                    p.update({"wb_pending": False, "wb_pass": False, "paper_reason": "觀察：抓不到確認用的 1H K 線"})
                    self.store.set_params(x["id"], p)
                continue
            bi = idx.get(x["bar_ts"])
            if bi is None:
                continue
            from app.score import score_signal
            btc = {c.ts: c.close for c in self.store.load_candles(self._src_of("BTC"), "BTC", "4h", 600)} \
                if market.key != "BTC" else {c.ts: c.close for c in bars[-600:]}
            fl = (self.store.market_status().get(market.key) or {}).get("flow") or {}
            upto = bars[: bi + 1]
            flow = {"funding_rate": fl.get("funding_last_8h", fl.get("funding_last")), "oi_change_24h_pct": fl.get("oi_24h"),
                    "price_change_24h_pct": (upto[-1].close / upto[-7].close - 1) if len(upto) > 7 else None,
                    "ls_ratio": fl.get("retail_ls")}
            wb = score_signal(upto, x["direction"], market.key, btc, h1[k: k + 1], h1[max(0, k - 200): k], flow)
            ok = wb.get("score") is not None and wb["score"] >= p.get("wb_gate", 90) and wb.get("confirm_1h") is True
            p.update({"wb": wb, "wb_pending": False, "wb_pass": ok})
            if ok:
                entry = h1[k].close
                sgn = 1 if x["direction"] == "LONG" else -1
                if (x["stop"] - entry) * sgn >= 0 or (x["tp1"] - entry) * sgn <= 0:
                    p.update({"wb_pass": False, "paper_reason": "觀察：1H 確認時價格已越過止損或 TP1"})
                else:
                    self.store.update_entry(x["id"], entry)
                    p.update({"paper": bool(p.get("paper_if_pass")),
                              "paper_reason": f"評分 {wb['score']} ≥ {p.get('wb_gate')}，1H 收盤確認；進場價改為 1H 收盤"})
            else:
                p["paper_reason"] = f"觀察：評分 {wb.get('score')}（未達 {p.get('wb_gate')} 或 1H 未確認）"
            self.store.set_params(x["id"], p)
            if ok and p.get("wb_pass"):
                self._dispatch(x["id"], market)

    async def _attach_and_flush(self, market: Market, now: int) -> None:
        """附上多周期共振後，再送出排隊中的開單通知（共振只是通知裡多一行，不影響要不要推）。"""
        try:
            await self._attach_mtf(market, now)
        except Exception:  # noqa: BLE001
            log.exception("mtf %s", market.key)
        queue, self._notify_queue = self._notify_queue, []
        for sid, m in queue:
            self._dispatch(sid, m)
        if market.kind == "radar":
            try:
                await self._radar_confirm(market, now)
            except Exception:  # noqa: BLE001
                log.exception("radar gate %s", market.key)

    async def _radar_confirm(self, market: Market, now: int) -> None:
        """雷達小幣新訊號（v0.4.165）：和實單同一組條件全部通過，才顯示、開模擬單、通知、下實單。
        資料抓不到時，收盤後 15 分鐘內每輪再試；逾時就放棄。"""
        for x in self.store.signals(market=market.key, mode="live", include_hidden=True):
            if not (x.get("params") or {}).get("radar_pending"):
                continue
            if self.radar_gate is None:
                why, retry = "沒有小幣條件檢查", False
            elif now - x["bar_close_ts"] > LATE_GRACE_SEC:
                why, retry = "收盤 15 分鐘內沒有完成小幣條件檢查", False
            else:
                try:
                    why, retry = await self.radar_gate(x, market.symbols["binance"])
                except Exception as e:  # noqa: BLE001
                    log.warning("radar gate %s: %s", market.key, e)
                    why, retry = f"小幣條件檢查失敗：{e}", True
            if why and retry:
                continue
            p = {**((self.store.signal(x["id"]) or x).get("params") or {}), "radar_pending": False, "radar_pass": why is None,
                 "paper": why is None, "radar_paper": why is None,
                 "paper_reason": f"觀察：{why}" if why else "雷達小幣：只做空、共振 4/4、限制全部通過（損益另計）"}
            self.store.set_params(x["id"], p)
            log.info("radar gate %s #%s: %s", market.key, x["id"], why or "pass")
            if why is None:
                self._dispatch(x["id"], market)

    def _dispatch(self, sid: int, market: Market) -> None:
        """開單通知＋自動下單（下單模組自己再檢查 paper、共振、資金流等條件）。"""
        if self.notifier is not None:
            self.notifier(self.store.signal(sid), {"market": market})  # type: ignore[arg-type]
        if self.executor is not None:
            try:
                self.executor(self.store.signal(sid), {"market": market})  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001
                log.exception("executor %s", sid)

    async def _attach_mtf(self, market: Market, now: int) -> None:
        """多周期共振（I-048）：新的即時訊號附上 30m／1h／2h／4h 共振數與持倉變化標籤。
        只寫進 params["mtf"] 給網頁顯示，不影響通知、模擬單或任何判斷（使用者 2026-12-16）。"""
        if "binance" not in market.symbols:
            return
        # 資金流（CVD，使用者 2026-12-17）同樣只寫進 params["cvd"] 給網頁與 Telegram 顯示
        jobs = [(k, f) for k, f in (("mtf", self.mtf_fetcher), ("cvd", self.cvd_fetcher)) if f is not None]
        for x in self.store.signals(market=market.key, include_hidden=True):
            p = x.get("params") or {}
            if x["mode"] != "live" or now - x["bar_close_ts"] > 3600:
                continue
            for key, fetch in jobs:
                if key in p:
                    continue
                try:
                    m = await fetch(market.symbols["binance"], x["direction"], x["bar_close_ts"])
                except Exception as e:  # noqa: BLE001
                    log.warning("%s %s: %s", key, market.key, e)
                    continue
                if m:
                    cur = self.store.signal(x["id"]) or x
                    self.store.set_params(x["id"], {**(cur.get("params") or {}), key: m})

    def _src_of(self, key: str) -> str:
        st = self.store.market_status().get(key) or {}
        return st.get("source") or (self.s.sources[0] if self.s.sources else "binance")

    def _checks(self, market: Market, strat: str, sig: Signal, bars: list[Candle], g: dict,
                mode: str) -> list[dict]:
        """信心檢查表（8 項，發布當下鎖定）：通過幾項＝信心。≥7 高、5–6 中、≤4 低。"""
        from app.backtest import strategy_verdicts
        from app.state import daily_bias
        upto = bars[: sig.bar_index + 1]
        v = strategy_verdicts(self.store).get(strat, "尚未驗證")
        bias = daily_bias(upto)
        risk = abs(sig.entry - sig.stop)
        last_tp = sig.tp3 or sig.tp2 or sig.tp1
        rr = abs(last_tp - sig.entry) / risk if risk else 0.0
        vols = [c.volume for c in upto[-21:-1]]
        vol_ok = bool(vols) and upto[-1].volume >= sum(vols) / len(vols)
        word = {"LONG": "多", "SHORT": "空", None: "不明"}
        if LIVE_GATES == "v2":
            # gates-v2：趨勢、到位、報酬風險已在分級（門 2、3、5）裡，檢查表只留其他 5 項；5 高、3–4 中、≤2 低
            return [
                {"name": "策略驗證通過", "ok": v == "通過", "text": f"最近一次完成的回測：{v}"},
                {"name": "日線方向一致", "ok": bias == sig.direction, "text": f"日線偏{word[bias]}"},
                {"name": "量能確認", "ok": vol_ok, "text": "訊號 K 線成交量 ≥ 20 根均量" if vol_ok else "訊號 K 線成交量低於 20 根均量"},
                {"name": "流動性合格", "ok": market.kind != "radar",
                 "text": "固定或自選標的" if market.kind != "radar" else "雷達自動加入的小幣，流動性與資料較不穩"},
                {"name": "資料即時", "ok": mode == "live", "text": "收盤後 15 分鐘內偵測" if mode == "live" else "偵測晚於收盤 15 分鐘"},
            ]
        return [
            {"name": "策略驗證通過", "ok": v == "通過", "text": f"最近一次完成的回測：{v}"},
            {"name": "趨勢一致", "ok": g["trend_ok"], "text": g["trend"]},
            {"name": "在關鍵位", "ok": g["location_ok"], "text": g["location"]},
            {"name": "日線方向一致", "ok": bias == sig.direction, "text": f"日線偏{word[bias]}"},
            {"name": "報酬風險比 ≥ 1.5", "ok": rr >= 1.5, "text": f"最遠目標 1 : {rr:.1f}"},
            {"name": "量能確認", "ok": vol_ok, "text": "訊號 K 線成交量 ≥ 20 根均量" if vol_ok else "訊號 K 線成交量低於 20 根均量"},
            {"name": "流動性合格", "ok": market.kind != "radar",
             "text": "固定或自選標的" if market.kind != "radar" else "雷達自動加入的小幣，流動性與資料較不穩"},
            {"name": "資料即時", "ok": mode == "live", "text": "收盤後 15 分鐘內偵測" if mode == "live" else "偵測晚於收盤 15 分鐘"},
        ]

    def _paper_rule(self, market: Market, strat: str, grade: str, sig: Signal | None = None) -> tuple[bool, str]:
        """開模擬單的規則：策略在已完成的驗證中「通過」、等級在 PAPER_GRADES、不是雷達自動加入的幣。
        不符合的訊號照樣記錄與追蹤結果，但歸在「觀察」，不算進模擬單損益。"""
        from app.backtest import strategy_verdicts
        v = strategy_verdicts(self.store).get(strat, "尚未驗證")
        trial = strat in self.s.paper_trial and v == "樣本不足"
        from app.strategies import PAPER_STRATEGIES
        forced = strat in PAPER_STRATEGIES
        if self.s.paper_require_validated and v != "通過" and not trial and not forced:
            return False, f"觀察：策略驗證{v}"
        if sig is not None and sig.entry and abs(sig.entry - sig.stop) / sig.entry * 100 > MAX_STOP_PCT:
            # 使用者 2026-12-09：不管什麼幣，止損超過 10% 一律不通知、不開模擬單（不硬縮止損）
            return False, f"觀察：止損 {abs(sig.entry - sig.stop) / sig.entry * 100:.1f}% 超過 {MAX_STOP_PCT:g}%"
        if not self.s.paper_any_grade and not grade_in(grade, self.s.paper_grades):
            return False, f"觀察：{grade} 級不在模擬單等級（{'、'.join(self.s.paper_grades)}）"
        if market.kind == "radar":
            if not self.s.paper_radar:
                return False, "觀察：雷達自動加入的幣不開模擬單"
            if trial:
                return False, "觀察：試驗組策略不在雷達小幣開單"
            # 使用者 2026-12-09：雷達小幣策略通過也開，但損益另計（不混進主績效）
            return True, f"雷達小幣：開模擬單（損益另計；策略驗證：{v}）"
        if trial:
            return True, "試驗組・樣本不足：使用者指定開模擬單，損益另計、不通知"
        if v != "通過":
            return True, f"使用者指定開模擬單（策略驗證：{v}）"
        return True, "符合規則，開模擬單"

    @staticmethod
    def _blocked(existing: list[dict], bar_close: int) -> bool:
        for e in existing:
            if e.get("mode") == "late":
                continue  # 遲到訊號不開單、不顯示（使用者 2026-12-11），不擋後面的新訊號
            if e["bar_close_ts"] <= bar_close and (e["exit_ts"] is None or e["exit_ts"] > bar_close):
                return True
        return False

    def _row(self, market: Market, source: str, sig: Signal, bar_close: int, now: int,
             mode: str, uid: str, tf: str | None = None) -> dict:
        return {"uid": uid, "market": market.key, "strategy": sig.strategy,
                "strategy_version": sig.strategy_version, "direction": sig.direction,
                "tf": tf or self.tf, "source": source, "bar_ts": sig.bar_ts,
                "bar_close_ts": bar_close, "detected_at": now, "mode": mode,
                "entry": sig.entry, "stop": sig.stop, "tp1": sig.tp1, "tp2": sig.tp2,
                "tp3": sig.tp3, "exit_plan": sig.exit_plan, "max_hold_bars": sig.max_hold_bars,
                "reasons": sig.reasons, "params": sig.params, "costs": self.s.costs.snapshot()}

    def _grade(self, sig: dict, bars: list[Candle], index: dict[int, int], now: int,
               flags: tuple[list[bool], list[bool]] | None = None, tf_sec: int | None = None,
               market: Market | None = None, forming: Candle | None = None) -> None:
        i = index.get(sig["bar_ts"])
        if i is None:
            return
        ef = None
        if flags is not None:
            ef = (flags[0] if sig["direction"] == "LONG" else flags[1])[i + 1:]
        o = grade(sig["direction"], sig["entry"], sig["stop"], sig["tp1"], sig["tp2"],
                  sig["tp3"], sig["exit_plan"], sig["max_hold_bars"], bars[i + 1:],
                  tf_sec or self.tf_sec, self.s.costs, exit_flags=ef)
        if o.status == "OPEN" and forming is not None:
            # 使用者 2026-12-17：止盈／止損一碰到就通知，不等 4H 收盤。用還沒收完那根的最高／最低價檢查，
            # 出場價、損益算法與回測完全一樣（都是用止盈／止損價），出場時間記「偵測到碰到」的時間。
            # 趨勢反轉（RULE，看收盤）與持有到期（TIMEOUT）還是等收盤才判斷。
            o2 = grade(sig["direction"], sig["entry"], sig["stop"], sig["tp1"], sig["tp2"],
                       sig["tp3"], sig["exit_plan"], sig["max_hold_bars"], bars[i + 1:] + [forming],
                       tf_sec or self.tf_sec, self.s.costs, exit_flags=ef)
            if o2.status == "OPEN" and o2.tp1_hit and not o.tp1_hit:
                o = o2
            elif o2.status != "OPEN" and o2.exit_reason in INTRABAR_EXITS and o2.exit_ts == forming.ts + (tf_sec or self.tf_sec):
                o2.exit_ts = now
                o = o2
        self.store.update_outcome(sig["id"], {
            "status": o.status, "tp1_hit": int(o.tp1_hit), "best_tp": o.best_tp,
            "exit_ts": o.exit_ts, "exit_reason": o.exit_reason, "gross_r": o.gross_r,
            "net_r": o.net_r, "cost_r": o.cost_r, "ambiguous": int(o.ambiguous),
            "bars_held": o.bars_held, "updated_at": now})
        if market is not None and self.notifier is not None and hasattr(self.notifier, "outcome") \
                and (o.status != "OPEN" or (o.tp1_hit and not sig.get("tp1_hit"))) and sig.get("notified") == 1:
            try:
                self.notifier.outcome(sig, self.store.signal(sig["id"]), market)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                log.exception("telegram outcome %s", sig["id"])

    async def scan_radar(self, radar_fn: Callable[[], Any]) -> dict | None:
        """小幣雷達一輪：存快照、記錄異動事件、更新事後表現。radar_fn 回傳 radar.scan() 結果。"""
        from app import radar
        now = int(self.now_fn())
        snap = await radar_fn()
        prices = snap.pop("prices", {})
        for coin in snap["coins"]:
            for ev in radar.radar_events(coin):
                key = radar.PREFIX + coin["coin"]
                metrics = {k: coin.get(k) for k in ("oi_3h", "oi_24h", "oi_multiple", "funding_last",
                                                    "retail_ls", "top_ls", "turnover_usd")}
                fid = self.store.insert_flow(key, ev, metrics, now, COOLDOWN_SEC)
                if fid and self.flow_notifier is not None:
                    self.flow_notifier({**ev, "id": fid, "ts": now},
                                       Market(key, coin["coin"] + "（小幣雷達）", "alt", {}))
        radar.update_outcomes(self.store, prices, now)
        try:  # R013 I-043：點火事件只記錄、追蹤 1h／4h／24h（不進資金異動、不通知、不開單）
            from app import r013
            evs = json.loads(self.store.get_meta("r013_ignite") or "[]")
            self.store.set_meta("r013_ignite", json.dumps(
                r013.track(evs, snap.get("ignite") or [], prices, now), ensure_ascii=False))
        except Exception:  # noqa: BLE001
            log.exception("r013 ignite track")
        if self.s.radar_signals:
            self._update_radar_markets(snap, now)
        self.store.set_meta("radar", json.dumps(snap, ensure_ascii=False))
        return snap

    def _update_radar_markets(self, snap: dict, now: int) -> None:
        """雷達前段（RADAR_DEEP）的幣自動加入掃描，跑策略與模型；最後出現後保留 radar_keep_hours，
        最多 radar_signal_max 個。有即時進行中單的幣另外保留到單結束，不佔這些名額（JIM 2026-12-21）。"""
        seen = json.loads(self.store.get_meta("radar_markets") or "{}")
        for c in snap["coins"][: self.s.radar_deep]:
            if c.get("symbol") == c["coin"] + "USDT":
                seen[c["coin"]] = now
        # 有即時進行中單的幣一定留著，否則止損／止盈不再結算（2026-12-18、12-21 FARTCOIN）。
        # v0.4.128（JIM 2026-12-21 選「維持 15，進行中單不佔名額」）：這些幣不佔 radar_signal_max；
        # 只算即時單（mode=live），加入名單時補出來的回測歷史單不算——之前 15 格有 12 格被它們佔住，
        # 熱度前 10 名有一半沒被掃到。
        held = {c: seen.get(c, now) for c in self._live_open_coins()}
        fresh = {coin: ts for coin, ts in seen.items()
                 if coin not in held and now - ts <= self.s.radar_keep_hours * 3600}
        keep = {**held, **dict(sorted(fresh.items(), key=lambda kv: kv[1], reverse=True)[: self.s.radar_signal_max])}
        self.store.set_meta("radar_markets", json.dumps(keep))
        set_radar_markets(list(keep))

    def _live_open_coins(self) -> list[str]:
        """有即時進行中單、而且不是固定／自選標的的幣（雷達幣，或已經掉出名單的孤兒單）。"""
        out = []
        for sg in self.store.signals(status="OPEN", include_hidden=True):
            k = sg["market"]
            p = sg.get("params") or {}
            if p.get("wb_gate") and not p.get("wb_pending") and not p.get("wb_pass"):
                continue   # 沒過評分門檻的超級趨勢單：不顯示、不開單，不必為它保留
            if p.get("radar_gate") and not p.get("radar_pending") and not p.get("radar_pass"):
                continue   # 沒通過小幣條件的（v0.4.165）同上
            if sg["mode"] == "live" and k not in out and (k not in MARKET_BY_KEY or MARKET_BY_KEY[k].kind == "radar") \
                    and k not in RETIRED_BY_KEY:
                out.append(k)
        return out

    def restore_radar_markets(self) -> None:
        if self.s.radar_signals:
            set_radar_markets(list(json.loads(self.store.get_meta("radar_markets") or "{}")))
        self._adopt_orphans()

    def _orphan_open_coins(self) -> list[str]:
        """有進行中即時單、卻不在任何掃描名單（固定、自選、雷達、已移出主幣）的幣。
        2026-12-21：FARTCOIN 12/18 空單在 12/18 修正前就掉出雷達名單，之後再也沒被掃描，
        止盈／止損一直沒結算（網頁現價照樣有，因為現價直接向幣安要）。"""
        out = []
        for sg in self.store.signals(status="OPEN"):
            k = sg["market"]
            if sg["mode"] == "live" and k not in MARKET_BY_KEY and k not in RETIRED_BY_KEY and k not in out:
                out.append(k)
        return out

    def _adopt_orphans(self) -> list[str]:
        """把孤兒單的幣加回雷達掃描名單（只走幣安），讓它們照常結算到出場為止。"""
        orphans = self._orphan_open_coins()
        if orphans:
            keep = json.loads(self.store.get_meta("radar_markets") or "{}")
            now = int(self.now_fn())
            for c in orphans:
                keep.setdefault(c, now)
            self.store.set_meta("radar_markets", json.dumps(keep))
            set_radar_markets(list(keep))
            log.warning("進行中單的幣不在掃描名單，已加回：%s", ",".join(orphans))
        return orphans

    @staticmethod
    def level_touched(sig: dict, price: float) -> bool:
        """現價是否已碰到這筆進行中單的任一出場價位（止損、TP1～TP3；TP1 後的保本＝進場價）。"""
        sgn = -1 if sig["direction"] == "SHORT" else 1
        if (price - sig["stop"]) * sgn <= 0:
            return True
        if sig.get("tp1_hit") and (price - sig["entry"]) * sgn <= 0:
            return True
        tps = [sig.get("tp2"), sig.get("tp3")] + ([] if sig.get("tp1_hit") else [sig.get("tp1")])
        return any(t and (price - t) * sgn >= 0 for t in tps)

    async def watch_exits(self, prices: dict[str, float], cooldown: float = 60.0) -> list[str]:
        """v0.4.126（JIM 2026-12-21：23:15 已碰 TP1，網頁與 TG 都沒跳）：排程掃描每 5 分鐘才一輪（加上
        掃完全部市場的時間），止盈／止損最慢要等好幾分鐘才發現。這裡每 10 秒用幣安全市場最新價看一次
        所有進行中的單，現價一碰到任何出場價位，就立刻重掃那個市場：判斷照舊用 K 線最高／最低價
        （和回測、排程掃描同一套 grade），只是提早跑，所以出場價、損益、通知規則都不變。
        prices：幣安合約代號 → 最新價。回傳這次重掃的市場。"""
        due: dict[str, Market] = {}
        now = time.time()
        for sg in self.store.signals(status="OPEN"):
            if sg["mode"] != "live" or sg["market"] in due:
                continue
            m = MARKET_BY_KEY.get(sg["market"]) or RETIRED_BY_KEY.get(sg["market"])
            sym = m.symbols.get("binance") if m else None
            p = prices.get(sym) if sym else None
            if not p or now - self._exit_rescan_at.get(m.key, 0) < cooldown:
                continue
            if self.level_touched(sg, p):
                due[m.key] = m
        for key, m in due.items():
            self._exit_rescan_at[key] = time.time()
            log.info("exit watch: %s 現價碰到出場價位，立刻重掃", key)
            try:
                async with self.scan_lock:
                    await self.scan_market(m)
            except Exception:  # noqa: BLE001
                log.exception("exit rescan %s failed", key)
        return list(due)

    async def scan_held(self, keys: list[str], close_ts: int, after: Callable[[], Awaitable[Any]],
                        tries: int = 4, wait: float = 2.0) -> list[str]:
        """v0.4.142（JIM 2026-12-24）：4H 收盤後先掃有實單的幣，每掃完一個就呼叫 after（對帳），
        規則出場（RULE／TIMEOUT）不用排在其他市場後面。判斷和排程掃描同一套，出場規則不變。
        剛收完的 K 線還抓不到就隔 wait 秒重試，最多 tries 次；仍抓不到就留給排程掃描。回傳有掃到新 K 線的市場。"""
        done = []
        for key in dict.fromkeys(keys):
            m = MARKET_BY_KEY.get(key) or RETIRED_BY_KEY.get(key)
            if m is None:
                continue
            for i in range(tries):
                if i:
                    await asyncio.sleep(wait)
                try:
                    async with self.scan_lock:
                        st = await self.scan_market(m)
                except Exception:  # noqa: BLE001
                    log.exception("held scan %s failed", key)
                    continue
                if (st.get("last_bar_close") or 0) >= close_ts:
                    done.append(key)
                    break
            await after()
        return done

    async def scan_all(self) -> list[dict]:
        out = []
        try:
            self._adopt_orphans()
        except Exception:  # noqa: BLE001
            log.exception("adopt orphans")
        for m in MARKETS:
            try:
                async with self.scan_lock:
                    out.append(await self.scan_market(m))
            except Exception as e:  # noqa: BLE001 — 單一市場失敗不影響其他市場
                log.exception("scan %s failed", m.key)
                out.append({"market": m.key, "state": "ERROR", "errors": [repr(e)]})
        for m in RETIRED:
            # 已移出主幣：只在還有進行中的單時才抓資料，追蹤到出場為止（雷達若另外加入同一幣，交給雷達掃描）
            if m.key in MARKET_BY_KEY or not self.store.signals(market=m.key, status="OPEN", include_hidden=True):
                continue
            try:
                async with self.scan_lock:
                    await self.scan_market(m)
            except Exception:  # noqa: BLE001
                log.exception("retired scan %s failed", m.key)
        self.store.set_meta("last_scan", str(int(self.now_fn())))
        return out
