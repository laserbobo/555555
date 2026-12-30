"""自動下單：用假的幣安回應測試（開發環境連不到交易所）。"""
import asyncio
from dataclasses import replace

import pytest

from app.config import Settings, load_settings
from app.store import Store
from app.trader import BinanceError, Trader, check_filters, floor_step, round_tick, weekend_pause


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch):
    monkeypatch.setattr("app.trader.FILL_RETRY_S", 0)


class FakeEx:
    def __init__(self, mark=100.0, dual=False, algo_404=False, sl_fail=False, be_fail=False):
        self.mark, self.dual, self.algo_404, self.sl_fail, self.be_fail = mark, dual, algo_404, sl_fail, be_fail
        self.calls = []
        self.pos = 0.0
        self.ext = 0.0          # 手動部位（同一個幣）
        self.manual_orders = []
        self.std = {}
        self.algos = {}
        self.next_id = 1
        self.trades = []
        self.income = []
        self.pos_extra = {}     # positionRisk 額外欄位（均價、未實現盈虧…）
        self.max_qty = "100000"
        self.tick = "0.01"

    async def __call__(self, method, path, params=None, signed=True):
        p = dict(params or {})
        self.calls.append((method, path, p))
        if path == "/fapi/v1/exchangeInfo":
            return {"symbols": [{"symbol": "BTCUSDT", "status": "TRADING", "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.001"},
                {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                {"filterType": "MIN_NOTIONAL", "notional": "5"}]},
                {"symbol": "PEPEUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT", "filters": [
                    {"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "1", "maxQty": "1000000"},
                    {"filterType": "MARKET_LOT_SIZE", "stepSize": "1", "minQty": "1", "maxQty": self.max_qty},
                    {"filterType": "PRICE_FILTER", "tickSize": self.tick},
                    {"filterType": "MIN_NOTIONAL", "notional": "5"}]},
                {"symbol": "DEADUSDT", "status": "SETTLING", "filters": []}]}
        if path == "/fapi/v1/positionSide/dual":
            return {"dualSidePosition": self.dual}
        if path == "/fapi/v3/positionRisk":
            if self.dual:
                return [{"symbol": p["symbol"], "positionSide": "LONG", "positionAmt": str(max(self.pos, 0))},
                        {"symbol": p["symbol"], "positionSide": "SHORT", "positionAmt": str(min(self.pos, 0) + self.ext)}]
            return [{"symbol": p.get("symbol", "BTCUSDT"), "positionSide": "BOTH", "positionAmt": str(self.pos + self.ext),
                     "markPrice": str(self.mark), **self.pos_extra}]
        if path == "/fapi/v1/openOrders":
            return list(self.manual_orders) + [{"orderId": k} for k in self.std]
        if path == "/fapi/v1/openAlgoOrders":
            return {"total": len(self.algos), "orders": [
                {"algoId": k, "orderType": o.get("type"), "side": o.get("side"), "triggerPrice": o.get("triggerPrice"),
                 "positionSide": o.get("positionSide", "BOTH")} for k, o in self.algos.items()]}
        if path == "/fapi/v1/marginType":
            raise BinanceError("No need to change margin type.", code=-4046, status=400)
        if path == "/fapi/v1/leverage":
            return {"leverage": p["leverage"]}
        if path == "/fapi/v1/premiumIndex":
            return {"markPrice": str(self.mark)}
        if path == "/fapi/v1/order" and method == "POST":
            if "stopPrice" in p:
                self.next_id += 1
                self.std[self.next_id] = p
                return {"orderId": self.next_id}
            q = float(p["quantity"])
            if self.dual:
                assert "reduceOnly" not in p and p["positionSide"] in ("LONG", "SHORT")
            self.pos += q if p["side"] == "BUY" else -q
            return {"orderId": 1, "executedQty": p["quantity"], "avgPrice": str(self.mark)}
        if path == "/fapi/v1/algoOrder" and method == "POST":
            if self.dual:
                assert "reduceOnly" not in p and p.get("positionSide") in ("LONG", "SHORT")
            if self.algo_404:
                raise BinanceError("not found", status=404)
            if self.be_fail and p["type"] == "STOP_MARKET" and p["triggerPrice"] == "100.0":
                raise BinanceError("Order would immediately trigger.", code=-2021, status=400)
            if p.get("closePosition") and p["type"] == "STOP_MARKET" and any(
                    o["type"] == "STOP_MARKET" and o.get("closePosition") for o in self.algos.values()):
                raise BinanceError("closePosition order exists", code=-4130, status=400)
            if self.sl_fail and p["type"] == "STOP_MARKET":
                raise BinanceError("Order would immediately trigger", code=-2021, status=400)
            self.next_id += 1
            self.algos[self.next_id] = p
            return {"algoId": self.next_id}
        if path == "/fapi/v1/algoOrder" and method == "DELETE":
            self.algos.pop(p["algoId"], None)
            return {}
        if path in ("/fapi/v1/algoOpenOrders", "/fapi/v1/allOpenOrders"):
            self.algos.clear()
            return {}
        if path == "/fapi/v1/income":
            return self.income
        if path == "/fapi/v1/userTrades":
            return self.trades
        raise AssertionError(f"unexpected {method} {path}")


def S(**kw):   # 小幣策略 v0.4.162 起全停；這裡放回 model_f，讓小幣下單規則仍有測試（恢復時可用）
    # 機制測試固定用 2000 × 5（價格 100 → 100 顆，好算）；實際預設金額見 test_core_default_size_and_daily_limit
    base = Settings(data_dir="/tmp", trade_enabled=True, binance_api_key="k", binance_api_secret="s",
                    trade_radar_strategies=("model_f",), trade_margin_u=2000.0)
    return replace(base, **kw)


def mk(ex, settings=None, funding=0.0001, interval=8, now=1_766_000_000):
    store = Store(":memory:")

    async def public(path, params):
        if path == "/fapi/v1/fundingInfo":
            return [{"symbol": "BTCUSDT", "fundingIntervalHours": interval}]
        return {"lastFundingRate": str(funding)}
    msgs = []
    t = Trader(settings or S(), store, http=ex, public=public, notify=msgs.append, now_fn=lambda: now)
    t.set_switch(True)
    return t, store, msgs


def sig(**kw):
    d = {"id": 1, "market": "BTC", "strategy": "macd_div", "direction": "LONG", "mode": "live", "entry": 100.0, "stop": 95.0,
         "tp1": 110.0, "tp2": None, "tp3": 120.0, "exit_plan": "half_tp1_be_tp3", "status": "OPEN",
         "params": {"paper": True, "mtf": {"n": 3, "of": 4}, "cvd": {"word": "有利", "text": "x"}}}
    d.update(kw)
    return d


class M:
    symbols = {"binance": "BTCUSDT"}
    kind = "core"


class Radar:
    symbols = {"binance": "PEPEUSDT"}
    kind = "radar"


def run(c):
    return asyncio.run(c)


def test_rounding():
    assert floor_step(1.23456, "0.001") == pytest.approx(1.234)
    assert round_tick(95.04, "0.10") == "95.0"
    assert round_tick(0.000348549, "0.0000001") == "0.0003485"


def test_filters():
    s = S()
    ok = {"rate_8h": 0.0001, "interval_h": 8}
    assert check_filters(sig(), ok, s) is None
    assert "1 小時" in check_filters(sig(), {"rate_8h": 0.0, "interval_h": 1}, s)
    assert "反太多" in check_filters(sig(), {"rate_8h": 0.00011, "interval_h": 8}, s)
    assert check_filters(sig(), {"rate_8h": 0.0001, "interval_h": 8}, s) is None      # 剛好基準 0.01% 放行
    assert check_filters(sig(), {"rate_8h": -0.002, "interval_h": 8}, s) is None   # 做多、費率負 → 對我們有利
    assert "反太多" in check_filters(sig(direction="SHORT"), {"rate_8h": -0.0002, "interval_h": 4}, s)
    assert "共振" in check_filters(sig(params={"paper": True, "mtf": {"n": 1}, "cvd": {"word": "有利"}}), ok, s)
    assert check_filters(sig(params={"paper": True, "mtf": {"n": 2}, "cvd": {"word": "有利"}}), ok, s) is None   # 主幣 2/4 即可
    assert "資金流不利" in check_filters(sig(params={"paper": True, "mtf": {"n": 4}, "cvd": {"word": "不利", "text": ""}}), ok, s)
    assert check_filters(sig(params={"paper": True, "mtf": {"n": 4}, "cvd": {"word": "中性"}}), ok, s) is None
    assert "沒有多周期" in check_filters(sig(params={"paper": True}), ok, s)
    # 雷達小幣不看共振（min_mtf=0）
    assert check_filters(sig(params={"paper": True, "mtf": {"n": 1}, "cvd": {"word": "有利"}}), ok, s, 0) is None
    assert check_filters(sig(params={"paper": True, "cvd": {"word": "中性"}}), ok, s, 0) is None
    assert "資金流不利" in check_filters(sig(params={"paper": True, "mtf": {"n": 0}, "cvd": {"word": "不利", "text": ""}}), ok, s, 0)


def test_open_places_entry_stop_tp1_tp3():
    ex = FakeEx(mark=100.0)
    t, store, msgs = mk(ex)
    rid = run(t.execute(sig(), M()))
    row = t.rows()[0]
    assert rid and row["status"] == "OPEN"
    assert row["qty"] == pytest.approx(100.0)          # 2000 × 5 / 100
    types = [(p["type"], p.get("closePosition"), p.get("quantity")) for p in ex.algos.values()]
    assert ("STOP_MARKET", "true", None) in types
    assert ("TAKE_PROFIT_MARKET", None, "70.000") in types   # 有 TP3 的方案 TP1 出 70%
    assert ("TAKE_PROFIT_MARKET", "true", None) in types
    lev = [p for m, path, p in ex.calls if path == "/fapi/v1/leverage"][0]
    assert lev["leverage"] == 5
    assert any("實單進場" in m for m in msgs)


def test_switch_off_or_disabled_does_nothing():
    ex = FakeEx()
    t, store, _ = mk(ex)
    t.set_switch(False)
    assert run(t.execute(sig(), M())) is None and ex.calls == []
    t2, _, _ = mk(FakeEx(), S(trade_enabled=False))
    assert t2.blocked_reason().startswith("未啟用")
    t3, _, _ = mk(FakeEx(), S(trade_env="live"))
    assert "正式盤" in t3.blocked_reason()


def test_skip_recorded_with_reason():
    ex = FakeEx()
    t, _, msgs = mk(ex, funding=0.0008)
    run(t.execute(sig(), M()))
    row = t.rows()[0]
    assert row["status"] == "SKIPPED" and "資金費率" in row["reason"]
    assert not any(c[1] == "/fapi/v1/order" for c in ex.calls)
    t2, _, _ = mk(FakeEx(), interval=1)
    run(t2.execute(sig(), M()))
    assert "1 小時" in t2.rows()[0]["reason"]


def test_not_paper_or_late_ignored():
    ex = FakeEx()
    t, _, _ = mk(ex)
    t(sig(params={"paper": False}), {"market": M()})
    t(sig(mode="late"), {"market": M()})
    assert t.rows() == []


def test_max_positions_and_daily_loss():
    ex = FakeEx()
    t, store, _ = mk(ex, S(trade_max_positions=1))
    run(t.execute(sig(), M()))
    run(t.execute(sig(id=2, market="ETH"), M()))
    assert "上限" in t.rows()[0]["reason"]
    t2, store2, _ = mk(FakeEx(), S(trade_daily_loss_u=500))
    with store2.lock, store2.conn:
        store2.conn.execute("INSERT INTO live_trades(signal_id,market,symbol,direction,env,status,created_at,closed_at,pnl_u)"
                            " VALUES(99,'SOL','SOLUSDT','LONG','testnet','CLOSED',1,?,-600)", (1_766_000_000,))
    run(t2.execute(sig(), M()))
    assert "虧損" in t2.rows()[0]["reason"]


def test_default_max_positions_is_10(monkeypatch):
    monkeypatch.delenv("TRADE_MAX_POSITIONS", raising=False)
    assert load_settings().trade_max_positions == S().trade_max_positions == 10
    t, store, _ = mk(FakeEx())

    def add_open(n):
        with store.lock, store.conn:
            store.conn.execute("INSERT INTO live_trades(signal_id,market,symbol,direction,env,status,created_at)"
                               " VALUES(?,?,?,'LONG','testnet','OPEN',1)", (100 + n, f"C{n}", f"C{n}USDT"))
    for n in range(9):
        add_open(n)
    run(t.execute(sig(), M()))                       # 第 10 筆照下
    assert t.rows()[0]["status"] == "OPEN"
    run(t.execute(sig(id=2, market="ETH"), M()))     # 第 11 筆跳過
    assert t.rows()[0]["status"] == "SKIPPED" and "上限 10 筆" in t.rows()[0]["reason"]


@pytest.mark.parametrize("free", ["812.4", None])
def test_insufficient_margin_no_position_no_retry(free):
    class Poor(FakeEx):
        async def __call__(self, method, path, params=None, signed=True):
            if path == "/fapi/v1/order" and method == "POST":
                self.calls.append((method, path, dict(params)))
                raise BinanceError("HTTP 400 -2019: Margin is insufficient.", code=-2019, status=400)
            if path == "/fapi/v3/account":
                if free is None:
                    raise BinanceError("連線失敗")
                return {"availableBalance": free}
            return await super().__call__(method, path, params, signed)
    ex = Poor()
    t, _, msgs = mk(ex)
    run(t.execute(sig(), M()))
    run(t.execute(sig(), M()))                       # 同一個訊號不會再試
    assert [r["status"] for r in t.rows()] == ["SKIPPED"] and "保證金不足" in t.rows()[0]["reason"]
    assert sum(c[1] == "/fapi/v1/order" for c in ex.calls) == 1
    assert ex.pos == 0 and not ex.algos and len(msgs) == 1
    assert msgs[0].startswith("💰 保證金不足，這筆沒開｜BTC 做多") and "需要約 2,000 U" in msgs[0]
    assert ("可用 812 U" in msgs[0]) == (free is not None)
    assert "-2019" not in msgs[0]


@pytest.mark.parametrize("mode,api,text", [("cross", "CROSSED", "全倉"), ("isolated", "ISOLATED", "逐倉")])
def test_margin_mode(mode, api, text):
    assert S().trade_margin_mode == "isolated"
    ex = FakeEx()
    t, _, msgs = mk(ex, S(trade_margin_mode=mode))
    run(t.execute(sig(), M()))
    paths = [c[1] for c in ex.calls]
    assert [p for _, path, p in ex.calls if path == "/fapi/v1/marginType"] == [{"symbol": "BTCUSDT", "marginType": api}]
    assert paths.index("/fapi/v1/marginType") < paths.index("/fapi/v1/order")
    assert t.rows()[0]["status"] == "OPEN" and f"倍（{text}）" in msgs[-1] and t.summary()["margin_mode"] == text


def test_margin_mode_not_touched_when_position_exists():
    ex = FakeEx()
    ex.ext = 1.0              # 該幣已有部位（例如還開著的逐倉單）→ 不去切換模式
    t, _, _ = mk(ex)
    run(t.execute(sig(), M()))
    assert t.rows()[0]["status"] == "SKIPPED" and not any(c[1] == "/fapi/v1/marginType" for c in ex.calls)


def test_margin_mode_failure_does_not_open():
    class Refuse(FakeEx):
        async def __call__(self, method, path, params=None, signed=True):
            if path == "/fapi/v1/marginType":
                raise BinanceError("refused", code=-4048, status=400)
            return await super().__call__(method, path, params, signed)
    ex = Refuse()
    t, _, _ = mk(ex)
    run(t.execute(sig(), M()))
    assert t.rows()[0]["status"] == "ERROR" and ex.pos == 0


def test_stop_failure_closes_position():
    ex = FakeEx(sl_fail=True)
    t, _, msgs = mk(ex)
    run(t.execute(sig(), M()))
    row = t.rows()[0]
    assert row["status"] == "ERROR" and "已市價平倉" in row["reason"]
    assert ex.pos == 0


def test_price_already_past_stop_skips():
    ex = FakeEx(mark=94.0)
    t, _, _ = mk(ex)
    run(t.execute(sig(), M()))
    assert t.rows()[0]["status"] == "SKIPPED" and ex.pos == 0


def test_legacy_endpoint_fallback():
    ex = FakeEx(algo_404=True)
    t, _, _ = mk(ex)
    run(t.execute(sig(), M()))
    assert t.rows()[0]["status"] == "OPEN"
    assert sum(1 for m, path, p in ex.calls if path == "/fapi/v1/order" and "stopPrice" in p) == 3


def test_reconcile_tp1_moves_stop_to_breakeven_then_close():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))
    ex.pos = 30.0                                   # TP1 成交 70 顆
    tp1 = t.rows()[0]["orders"]["tp1"]["id"]; ex.algos.pop(tp1)
    run(t.reconcile())
    row = t.rows()[0]
    assert row["be_moved"] == 1
    stops = [p for p in ex.algos.values() if p["type"] == "STOP_MARKET"]
    assert len(stops) == 1 and stops[0]["triggerPrice"] == "100.0"
    ex.pos = 0.0
    ex.trades = [{"side": "SELL", "qty": "100", "realizedPnl": "700", "commission": "4"},
                 {"side": "BUY", "qty": "100", "realizedPnl": "0", "commission": "1"}]
    run(t.reconcile())
    row = t.rows()[0]
    assert row["status"] == "CLOSED" and row["pnl_u"] == pytest.approx(695)
    assert any("實單出場" in m for m in msgs)


def test_reconcile_follows_paper_rule_exit():
    ex = FakeEx()
    t, store, _ = mk(ex)
    run(t.execute(sig(exit_plan="half_tp1_trail", tp3=None), M()))
    store.signal = lambda i: sig(status="CLOSED", exit_reason="RULE")
    run(t.reconcile())
    assert ex.pos == 0 and t.rows()[0]["status"] == "CLOSED"


def test_hedge_mode_supported():
    ex = FakeEx(dual=True)
    t, store, _ = mk(ex)
    run(t.execute(sig(), M()))
    r = t.rows()[0]
    assert r["status"] == "OPEN" and r["orders"]["ps"] == "LONG" and ex.pos == pytest.approx(100)
    assert run(t.close_all()) == 1 and ex.pos == 0


def test_skip_when_manual_position_exists():
    ex = FakeEx()
    ex.ext = -5.0                      # 手動空單
    t, _, _ = mk(ex)
    run(t.execute(sig(), M()))
    r = t.rows()[0]
    assert r["status"] == "SKIPPED" and "手動" in r["reason"] and ex.pos == 0
    ex2 = FakeEx()
    ex2.manual_orders = [{"orderId": 9}]
    t2, _, _ = mk(ex2)
    run(t2.execute(sig(), M()))
    assert t2.rows()[0]["status"] == "SKIPPED" and "掛單" in t2.rows()[0]["reason"]


def test_close_all_only_touches_bot_qty_and_orders():
    ex = FakeEx()
    t, _, _ = mk(ex)
    run(t.execute(sig(), M()))
    ex.ext = 7.0                       # 之後使用者在同一個幣手動加了 7 顆
    ex.manual_orders = [{"orderId": 9}]
    run(t.close_all())
    assert ex.pos == 0 and ex.ext == 7.0
    assert not any(path in ("/fapi/v1/algoOpenOrders", "/fapi/v1/allOpenOrders") for _, path, _ in ex.calls)


def test_secret_not_in_repr():
    s = S(binance_api_secret="SUPERSECRET", binance_api_key="KEYVALUE")
    assert "SUPERSECRET" not in repr(s) and "KEYVALUE" not in repr(s)


def test_testnet_drill_full_path():
    ex = FakeEx(mark=100.0)
    t, store, msgs = mk(ex)
    t.set_switch(False)                       # 演練不看開關
    out = []
    assert run(t.test_run("BTC", "LONG", say=out.append)) is True
    assert ex.pos == 0
    row = t.rows()[0]
    assert row["status"] == "CLOSED" and row["market"] == "測試 BTC" and row["signal_id"] < 0 and row["be_moved"] == 1
    assert store.signals() == []


def test_drill_refuses_live():
    t, _, _ = mk(FakeEx(), S(trade_env="live", trade_live_confirm="I_UNDERSTAND"))
    out = []
    assert run(t.test_run(say=out.append)) is False and "測試網" in out[0]


def test_be_immediate_trigger_closes_at_market():
    ex = FakeEx(be_fail=True)
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))
    ex.pos = 30.0
    ex.algos.pop(t.rows()[0]["orders"]["tp1"]["id"])
    run(t.reconcile())
    row = t.rows()[0]
    assert ex.pos == 0 and row["status"] == "CLOSED" and "保本" in row["reason"]


def test_drill_cleans_up_when_be_triggers():
    ex = FakeEx(be_fail=True)
    t, store, _ = mk(ex)
    out = []
    assert run(t.test_run("BTC", "LONG", say=out.append)) is True
    assert ex.pos == 0 and ex.algos == {}
    assert t.rows()[0]["status"] == "CLOSED"


def test_stop_5_to_10pct_half_margin_over_10_skipped():
    # 使用者 2026-12-22：≤ 5% 原倉位；5%～10% 保證金減半；> 10% 不下
    ok = {"rate_8h": 0.0, "interval_h": 8}
    assert check_filters(sig(stop=91.0), ok, S()) is None           # 9% → 可以下
    assert "10%" in check_filters(sig(stop=89.0), ok, S())          # 11% → 跳過
    ex = FakeEx(mark=101.0)                                         # 進場價算 4.5%、現價算 5.4% → 減半
    t, _, msgs = mk(ex)
    run(t.execute(sig(stop=95.5), M()))
    r = t.rows()[0]
    assert r["status"] == "OPEN" and "減半" in r["reason"] and "1,000 U" in msgs[-1]
    assert abs(ex.pos - 1000 * 5 / 101.0) < 0.01
    ex = FakeEx(mark=100.0)                                         # 剛好 5% → 原倉位
    t, _, msgs = mk(ex)
    run(t.execute(sig(stop=95.0), M()))
    assert t.rows()[0]["status"] == "OPEN" and ex.pos == 100 and "減半" not in msgs[-1]
    ex = FakeEx(mark=103.0)                                         # 止損 92.5 → 現價算 10.2%
    t, _, _ = mk(ex)
    run(t.execute(sig(stop=92.5), M()))
    assert t.rows()[0]["status"] == "SKIPPED" and "現價" in t.rows()[0]["reason"] and ex.pos == 0
    ex = FakeEx()                                                   # 小幣也減半
    t, _, msgs = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="model_f", stop=94.0), Radar()))
    assert t.rows()[0]["status"] == "OPEN" and ex.pos == 50 and "1,000 U" in msgs[-1]


def test_core_default_size_and_daily_limit(monkeypatch):
    # 使用者 2026-12-31：主幣每筆 15000 U（3000 × 5），止損 > 5% 減半 7500 U；當日虧損上限 2100 U；小幣金額不變
    for k in ("TRADE_MARGIN_U", "TRADE_RADAR_MARGIN_U", "TRADE_DAILY_LOSS_U", "TRADE_LEVERAGE"):
        monkeypatch.delenv(k, raising=False)
    d = load_settings()
    assert (d.trade_margin_u, d.trade_leverage, d.trade_radar_margin_u, d.trade_daily_loss_u) == (3000, 5, 2000, 2100)
    s = S(trade_margin_u=d.trade_margin_u)
    for stop, pos, margin in ((95.0, 150, "3,000 U"), (94.0, 75, "1,500 U"), (89.0, 0, None)):
        ex = FakeEx(mark=100.0)
        t, _, msgs = mk(ex, s)
        run(t.execute(sig(stop=stop), M()))
        assert ex.pos == pos and (margin is None or margin in msgs[-1])
    for pnl, blocked in ((-2099.0, False), (-2100.0, True)):
        t, _, _ = mk(FakeEx(), s)
        t.today_pnl = lambda pnl=pnl: pnl
        run(t.execute(sig(), M()))
        assert ("虧損達上限 2,100 U" in t.rows()[0]["reason"]) == blocked


def test_would_size_keeps_old_core_records():
    from app.trader import CORE_3000_SINCE as T0
    t, _, _ = mk(FakeEx(), S(trade_margin_u=3000.0))
    assert t._would_size("ETH", 100, 95, T0 - 1) == 10000 and t._would_size("ETH", 100, 92, T0 - 1) == 5000
    assert t._would_size("ETH", 100, 95, T0) == 15000 and t._would_size("ETH", 100, 92, T0) == 7500
    assert t._would_size("PEPE", 100, 95, T0) == 10000


def test_radar_other_strategies_not_traded():
    for st in ("macd_div", "supertrend"):
        ex = FakeEx()
        t, _, _ = mk(ex)
        assert run(t.execute(sig(market="PEPE", strategy=st), Radar())) is None and t.rows() == [] and ex.calls == []


@pytest.mark.parametrize("plan,tp3,tp1_qty", [("half_tp1_be_tp3", 120.0, 70), ("full_at_tp1", None, 100)])
def test_radar_model_f_trades(plan, tp3, tp1_qty):
    # 使用者 2026-12-28：小幣 F 也下實單；有 TP2 的 TP1 出 70%，沒有的 TP1 全出
    ex = FakeEx()
    t, _, msgs = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="model_f", exit_plan=plan, tp3=tp3), Radar()))
    r = t.rows()[0]
    assert r["status"] == "OPEN" and ex.pos == 100 and "2,000 U" in msgs[-1]
    assert t.summary()["radar_strategy_names"] == ["F 單邊趨勢延續"]
    assert r["tp1_qty"] == tp1_qty and ("tp3" in r["orders"]) == (tp3 is not None) and "sl" in r["orders"]


def test_radar_model_f_uses_radar_limits():
    bad_cvd = {"paper": True, "mtf": {"n": 0, "of": 4}, "cvd": {"word": "不利"}}
    adverse = {"paper": True, "mtf": {"n": 4, "of": 4, "tag": "新空增倉"}, "cvd": {"word": "中性"}}
    low_mtf = {"paper": True, "mtf": {"n": 0, "of": 4}, "cvd": {"word": "中性"}}
    for kw, funding, status, pos in (({"params": low_mtf}, 0.0005, "OPEN", 100), ({}, 0.00051, "SKIPPED", 0),
                                     ({"params": bad_cvd}, 0.0, "SKIPPED", 0), ({"params": adverse}, 0.0, "SKIPPED", 0),
                                     ({"stop": 94.0}, 0.0, "OPEN", 50), ({"stop": 89.0}, 0.0, "SKIPPED", 0)):
        ex = FakeEx()
        t, _, _ = mk(ex, funding=funding)
        run(t.execute(sig(market="PEPE", strategy="model_f", **kw), Radar()))
        assert t.rows()[0]["status"] == status and ex.pos == pos, (kw, funding, t.rows()[0]["reason"])


def test_radar_strategies_env(monkeypatch):
    monkeypatch.delenv("TRADE_RADAR_STRATEGIES", raising=False)
    assert load_settings().trade_radar_strategies == ()
    monkeypatch.setenv("TRADE_RADAR_STRATEGIES", "vegas_vol,model_f,supertrend,macd_div")   # 主機 .env 還寫著舊值：全部略過
    assert load_settings().trade_radar_strategies == ()
    t, _, _ = mk(FakeEx(), settings=S(trade_radar_strategies=()))
    assert run(t.execute(sig(market="PEPE", strategy="model_f"), Radar())) is None and t.rows() == []
    assert t.summary()["radar"] is False


def test_page_hides_alt_rows_but_never_open_positions():
    """JIM 2026-12-31「網頁只留主幣」：小幣舊單不列，持倉中的實單一定列（即使排在很後面）；總計照算並標明小幣部分。"""
    t, store, _ = mk(FakeEx())
    def add(i, market, status, orders="{}", pnl=None):
        store.conn.execute("INSERT INTO live_trades(signal_id,market,symbol,direction,env,status,reason,created_at,orders,pnl_u,fee_u)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (i, market, market + "USDT", "LONG", t.env, status, "", i, orders, pnl, 1.0))
    add(1, "PEPE", "OPEN")
    add(2, "WIF", "CLOSED", pnl=-30.0)
    add(3, "WIF", "SKIPPED")
    add(4, "BONK", "ERROR", '{"setup": {"a": 1}, "cid": "x"}')
    add(5, "BONK", "ERROR")
    add(6, "ETH", "CLOSED", pnl=50.0)
    for i in range(7, 47):
        add(i, "ETH", "SKIPPED")
    rows = t.page_rows(30)
    assert len(rows) == 32 and [r["signal_id"] for r in rows if r["market"] != "ETH"] == [4, 1]
    d = t.totals()["done"]
    assert (d["n"], d["u"], d["alt_n"], d["alt_u"]) == (2, 20.0, 1, -30.0)


def test_radar_vegas_vol_not_traded():
    """JIM 2026-12-31：雷達小幣停用 Vegas＋量能，不下、也不記一列。"""
    ex = FakeEx()
    t, _, _ = mk(ex)
    assert run(t.execute(sig(market="PEPE", strategy="vegas_vol"), Radar())) is None and t.rows() == [] and ex.pos == 0


def test_radar_trades_with_2000_margin():
    ex = FakeEx()
    t, _, msgs = mk(ex)
    rid = run(t.execute(sig(market="PEPE", strategy="model_f"), Radar()))
    r = t.rows()[0]
    assert rid and r["status"] == "OPEN" and r["symbol"] == "PEPEUSDT"
    assert ex.pos == 100   # 2000 U × 5 倍 / 100
    assert "2,000 U" in msgs[-1]


def test_radar_ignores_mtf_but_core_does_not():
    # 使用者 2026-12-21：小幣不看多周期共振；主幣要 ≥ 2/4
    low = {"paper": True, "mtf": {"n": 1, "of": 4}, "cvd": {"word": "中性"}}
    ex = FakeEx()
    t, _, _ = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="model_f", params=low), Radar()))
    assert t.rows()[0]["status"] == "OPEN"
    ex2 = FakeEx()
    t2, _, _ = mk(ex2)
    run(t2.execute(sig(id=2, strategy="macd_div", params=low), M()))
    r = t2.rows()[0]
    assert r["status"] == "SKIPPED" and "共振" in r["reason"]


@pytest.mark.parametrize("direction,tag,ok", [
    ("LONG", "新空增倉", False), ("SHORT", "新多增倉", False),
    ("LONG", "新多增倉", True), ("SHORT", "新空增倉", True),
    ("LONG", "多頭平倉", True), ("SHORT", "空頭平倉", True), ("LONG", None, True)])
def test_radar_skips_adverse_mtf(direction, tag, ok):
    # 使用者 2026-12-22：小幣不看幾個同向，但共振標示「不利」就不下單
    mtf = {"n": 0, "of": 4, **({"tag": tag} if tag else {})}
    p = {"paper": True, "mtf": mtf, "cvd": {"word": "中性"}}
    px = {} if direction == "LONG" else {"stop": 105.0, "tp1": 90.0, "tp3": 80.0}
    ex = FakeEx()
    t, _, _ = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="model_f", direction=direction, params=p, **px), Radar()))
    r = t.rows()[0]
    if ok:
        assert r["status"] == "OPEN"
    else:
        assert r["status"] == "SKIPPED" and "共振不利" in r["reason"] and ex.pos == 0


@pytest.mark.parametrize("n,tag,ok", [
    (2, "新多增倉", True), (2, "多頭平倉", True), (2, None, True),
    (1, "新多增倉", False), (2, "新空增倉", False), (3, "新空增倉", False)])
def test_core_mtf_2_and_not_adverse(n, tag, ok):
    # 使用者 2026-12-22：主幣共振至少 2/4，而且標示「不利」不下單
    p = {"paper": True, "mtf": {"n": n, "of": 4, **({"tag": tag} if tag else {})}, "cvd": {"word": "中性"}}
    ex = FakeEx()
    t, _, _ = mk(ex)
    run(t.execute(sig(params=p), M()))
    r = t.rows()[0]
    assert r["status"] == ("OPEN" if ok else "SKIPPED")
    if not ok:
        assert "共振" in r["reason"] and ex.pos == 0


@pytest.mark.parametrize("rate,radar_ok,core_ok", [
    (0.0001, True, True), (0.0003, True, False), (0.0005, True, False), (0.00051, False, False)])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_radar_funding_cap_005_core_001(direction, rate, radar_ok, core_ok):
    px = {} if direction == "LONG" else {"stop": 105.0, "tp1": 95.0, "tp3": 85.0}
    for market, strategy, m, ok, cap in (("PEPE", "model_f", Radar(), radar_ok, "0.05%"),
                                         ("BTC", "macd_div", M(), core_ok, "0.01%")):
        t, _, _ = mk(FakeEx(), funding=rate if direction == "LONG" else -rate)
        run(t.execute(sig(market=market, strategy=strategy, direction=direction, **px), m))
        r = t.rows()[0]
        if ok:
            assert r["status"] == "OPEN", r["reason"]
        else:
            assert r["status"] == "SKIPPED" and f"上限 {cap}" in r["reason"]


@pytest.mark.parametrize("hourly,ok", [
    (0.00001, True), (0.00015, True), (0.00016, False), (-0.00015, True), (-0.00016, False), (-0.02, False)])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_radar_hourly_settlement_cap_0015(direction, hourly, ok):
    # 使用者 2026-12-22：每小時結算的小幣可下，每小時單次費率不分方向 ≤ 0.015%（負值＝順向，同樣受限）；主幣仍跳過
    px = {} if direction == "LONG" else {"stop": 105.0, "tp1": 95.0, "tp3": 85.0}
    rate = hourly if direction == "LONG" else -hourly
    for market, strategy, m in (("PEPE", "model_f", Radar()), ("BTC", "macd_div", M())):
        t, _, _ = mk(FakeEx(), funding=rate)
        t._ivs, t._ivs_at = {"BTCUSDT": 1, **{x: 1 for x in Radar.symbols.values()}}, t.now_fn()
        run(t.execute(sig(market=market, strategy=strategy, direction=direction, **px), m))
        r = t.rows()[0]
        if market == "BTC":
            assert r["status"] == "SKIPPED" and "每 1 小時結算" in r["reason"]
        elif ok:
            assert r["status"] == "OPEN", r["reason"]
        else:
            assert r["status"] == "SKIPPED" and "上限 ±0.015%" in r["reason"]


def test_radar_off():
    ex = FakeEx()
    t, _, _ = mk(ex, settings=S(trade_radar=False))
    assert run(t.execute(sig(market="PEPE", strategy="model_f"), Radar())) is None and t.rows() == []


def test_radar_not_listed_or_not_trading_skipped():
    for sym in ("NOPEUSDT", "DEADUSDT"):
        ex = FakeEx()
        t, _, _ = mk(ex)

        class R(Radar):
            symbols = {"binance": sym}
        run(t.execute(sig(market=sym[:-4], strategy="model_f"), R()))
        r = t.rows()[0]
        assert r["status"] == "SKIPPED" and sym in r["reason"] and ex.pos == 0


def test_radar_qty_over_max_or_coarse_tick_skipped():
    ex = FakeEx()
    ex.max_qty = "10"
    t, _, _ = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="model_f"), Radar()))
    assert t.rows()[0]["status"] == "SKIPPED" and "上限" in t.rows()[0]["reason"] and ex.pos == 0
    ex = FakeEx()
    ex.tick = "1"
    t, _, _ = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="model_f"), Radar()))
    assert t.rows()[0]["status"] == "SKIPPED" and "精度" in t.rows()[0]["reason"] and ex.pos == 0


def test_watchlist_not_traded():
    class W(Radar):
        kind = "watch"
    ex = FakeEx()
    t, _, _ = mk(ex)
    assert run(t.execute(sig(market="PEPE", strategy="model_f"), W())) is None and ex.calls == []


def test_manual_partial_close_does_not_move_be():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))
    ex.pos = 60.0                       # 使用者在 App 平掉 40 顆，TP1 單還掛著
    run(t.reconcile())
    row = t.rows()[0]
    assert row["be_moved"] == 0 and "手動減倉" in row["reason"] and row["status"] == "OPEN"
    assert [p["triggerPrice"] for p in ex.algos.values() if p["type"] == "STOP_MARKET"] == ["95.0"]


def test_manual_full_close_recorded():
    ex = FakeEx()
    t, store, _ = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))
    ex.pos = 0.0
    ex.algos.clear()
    ex.trades = [{"realizedPnl": "-50", "commission": "5"}]
    run(t.reconcile())
    row = t.rows()[0]
    assert row["status"] == "CLOSED" and row["pnl_u"] == pytest.approx(-55) and "手動平倉" in row["reason"]
    run(t.reconcile())                   # 不會重新進場
    assert ex.pos == 0 and len(t.rows()) == 1


def test_cancelled_stop_is_replaced():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))
    sl = t.rows()[0]["orders"]["sl"]["id"]
    ex.algos.pop(sl)                     # 使用者在 App 撤掉止損
    run(t.reconcile())
    row = t.rows()[0]
    assert row["orders"]["sl"]["id"] != sl and "重新掛回" in row["reason"]
    assert any(p["type"] == "STOP_MARKET" for p in ex.algos.values())


def test_core_only_macd_div():
    # 使用者 2026-12-21：主幣只下 MACD 柱背離
    for st in ("vegas", "vegas_vol", "supertrend", "model_f"):
        ex = FakeEx()
        t, _, _ = mk(ex)
        assert run(t.execute(sig(strategy=st), M())) is None and t.rows() == [] and ex.calls == []
    ex = FakeEx()
    t, _, _ = mk(ex)
    assert run(t.execute(sig(strategy="macd_div"), M())) and t.rows()[0]["status"] == "OPEN"


def test_weekend_pause_window():
    from datetime import datetime
    from app.metrics import TAIPEI

    def ts(y, mo, d, h, mi=0):
        return datetime(y, mo, d, h, mi, tzinfo=TAIPEI).timestamp()
    # 2026-12-19 = 週六，12-21 = 週一
    assert not weekend_pause(ts(2026, 12, 19, 7, 59))
    assert weekend_pause(ts(2026, 12, 19, 8, 0))
    assert weekend_pause(ts(2026, 12, 20, 12, 0))
    assert weekend_pause(ts(2026, 12, 21, 4, 59))
    assert not weekend_pause(ts(2026, 12, 21, 5, 0))
    assert not weekend_pause(ts(2026, 12, 18, 23, 0))


def test_core_weekend_skipped_radar_not():
    from datetime import datetime
    from app.metrics import TAIPEI
    sat = datetime(2026, 12, 19, 9, 0, tzinfo=TAIPEI).timestamp()
    ex = FakeEx()
    t, _, _ = mk(ex, now=sat)
    assert run(t.execute(sig(strategy="macd_div"), M()))
    r = t.rows()[0]
    assert r["status"] == "SKIPPED" and "週末" in r["reason"] and ex.calls == []
    # 關掉設定就照下
    ex = FakeEx()
    t, _, _ = mk(ex, settings=replace(S(), trade_core_weekend_pause=False), now=sat)
    assert run(t.execute(sig(strategy="macd_div"), M())) and t.rows()[0]["status"] == "OPEN"


def test_radar_trades_on_weekend():
    from datetime import datetime
    from app.metrics import TAIPEI
    sun = datetime(2026, 12, 20, 15, 0, tzinfo=TAIPEI).timestamp()
    ex = FakeEx()
    t, _, _ = mk(ex, now=sun)
    assert run(t.execute(sig(market="PEPE", strategy="model_f"), Radar())) and t.rows()[0]["status"] == "OPEN"


# ---------------------------------------------------------- 實單即時浮動損益（v0.4.134）
def test_floats_match_binance_app():
    """JIM 2026-12-22 截圖：PORTAL 多單，App 未實現 -105.29、收益率 -10.73%、已實現 -3.01。"""
    ex = FakeEx()
    t, _, _ = mk(ex)
    rid = t._insert(sig(), "BTCUSDT", "OPEN", "已進場", qty=337702.3, entry=0.01480594, opened_at=1_766_000_000)
    ex.pos, ex.mark = 337702.3, 0.01453
    ex.pos_extra = {"entryPrice": "0.0148417", "unRealizedProfit": "-105.29"}
    ex.income = [{"incomeType": "COMMISSION", "income": "-2.51", "asset": "USDT"},
                 {"incomeType": "FUNDING_FEE", "income": "-0.50", "asset": "USDT"},
                 {"incomeType": "TRANSFER", "income": "999", "asset": "USDT"}]
    f = run(t.floats())[rid]
    assert f["float_u"] == -105.29 and round(f["float_pct"] * 100, 2) == -10.73
    assert f["entry"] == 0.0148417 and f["realized_u"] == pytest.approx(-3.01)
    n = len(ex.calls)
    run(t.floats())
    assert len(ex.calls) == n                       # 快取期間不重複問幣安
    t._pos_until, ex.pos = 0, 0.0                   # 已全平、還沒對帳
    f = run(t.floats())[rid]
    assert f["left"] == 0 and f["float_u"] is None


def test_reconcile_fixes_entry_and_be_stop_uses_it():
    ex = FakeEx()
    t, _, _ = mk(ex)
    run(t.execute(sig(), M()))
    ex.pos_extra = {"entryPrice": "100.4"}          # 真正成交均價，和下單前標記價 100 不同
    ex.ext = 5.0
    run(t.reconcile())
    assert t.rows()[0]["entry"] == 100.0            # 手動加過倉，均價已混合，不採用
    ex.ext = 0.0
    run(t.reconcile())
    assert t.rows()[0]["entry"] == 100.4
    ex.pos = 30.0
    ex.algos.pop(t.rows()[0]["orders"]["tp1"]["id"])
    run(t.reconcile())
    stops = [p["triggerPrice"] for p in ex.algos.values() if p["type"] == "STOP_MARKET"]
    assert stops == ["100.4"]


def test_floats_short_and_fallback_price():
    ex = FakeEx()
    t, _, _ = mk(ex)
    rid = run(t.execute(sig(direction="SHORT", stop=105.0, tp1=90.0, tp3=80.0), M()))
    ex.mark = 98.0
    assert run(t.floats())[rid]["float_u"] == pytest.approx(200)

    async def down(*a, **k):
        raise BinanceError("連線失敗")
    t.http, t._pos_until = down, 0
    assert run(t.floats({"BTCUSDT": 101.0}))[rid]["float_u"] == pytest.approx(-100)
    t._pos_until = 0
    assert run(t.floats())[rid]["float_u"] is None


def test_rows_only_current_env():
    ex = FakeEx()
    t, _, _ = mk(ex)
    t._insert(sig(id=-5, market="測試 BTC"), "BTCUSDT", "CLOSED", "測試單", pnl_u=-6.5)
    t.s = replace(t.s, trade_env="live")
    t._insert(sig(id=7), "BTCUSDT", "OPEN", "已進場", qty=1.0, entry=100.0)
    assert [r["market"] for r in t.rows(30, env=t.env)] == ["BTC"]
    assert len(t.rows()) == 2


def _tp1_filled(ex, t):
    run(t.execute(sig(), M()))
    ex.pos = 30.0
    ex.algos.pop(t.rows()[0]["orders"]["tp1"]["id"])


def test_tp1_with_manual_full_stop_keeps_position_and_retries():
    # 使用者撤掉機器人的止損、自己掛一張全部平倉止損：不可市價平倉；他撤掉後機器人補掛保本
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    _tp1_filled(ex, t)
    ex.algos.pop(t.rows()[0]["orders"]["sl"]["id"])
    ex.algos[999] = {"type": "STOP_MARKET", "closePosition": "true", "triggerPrice": "100.5"}
    run(t.reconcile())
    run(t.reconcile())
    row = t.rows()[0]
    assert ex.pos == 30.0 and row["status"] == "OPEN" and row["be_moved"] == 0 and 999 in ex.algos
    assert sum("還沒掛上" in m for m in msgs) == 1
    ex.algos.pop(999)
    run(t.reconcile())
    assert t.rows()[0]["be_moved"] == 1
    assert [p["triggerPrice"] for p in ex.algos.values() if p["type"] == "STOP_MARKET"] == ["100.0"]


def test_tp1_with_manual_reduce_only_stop_still_moves_be():
    # 使用者手動加掛「指定數量、只減倉」的止損：不影響機器人移保本，也不會被撤
    ex = FakeEx()
    t, store, _ = mk(ex)
    store.signal = lambda i: sig()
    _tp1_filled(ex, t)
    ex.algos[999] = {"type": "STOP_MARKET", "quantity": "30", "reduceOnly": "true", "triggerPrice": "100.0"}
    run(t.reconcile())
    assert t.rows()[0]["be_moved"] == 1 and 999 in ex.algos and ex.pos == 30.0


def test_replaced_by_manual_full_stop_before_tp1_not_closed():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))
    ex.algos.pop(t.rows()[0]["orders"]["sl"]["id"])
    ex.algos[999] = {"type": "STOP_MARKET", "closePosition": "true", "triggerPrice": "97"}
    run(t.reconcile())
    run(t.reconcile())
    assert ex.pos == 100.0 and t.rows()[0]["status"] == "OPEN"
    assert sum("沿用" in m for m in msgs) == 1


def test_reconcile_repeated_failure_alerts_once():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))

    async def down(*a, **k):
        raise BinanceError("timeout")
    t.http = down
    for _ in range(10):
        run(t.reconcile())
    assert sum("對帳連續失敗" in m for m in msgs) == 1


def test_watch_positions_moves_be_as_soon_as_qty_changes():
    ex = FakeEx()
    t, store, _ = mk(ex)
    store.signal = lambda i: sig()
    assert run(t.watch_positions()) is False and ex.calls == []      # 沒有持倉不呼叫幣安
    run(t.execute(sig(), M()))
    assert run(t.watch_positions()) is False
    n = len(ex.calls)
    assert run(t.watch_positions()) is False and len(ex.calls) == n + 1   # 沒變動只花一次請求
    ex.pos = 30.0
    ex.algos.pop(t.rows()[0]["orders"]["tp1"]["id"])
    assert run(t.watch_positions()) is True
    assert t.rows()[0]["be_moved"] == 1
    assert [p["triggerPrice"] for p in ex.algos.values() if p["type"] == "STOP_MARKET"] == ["100.0"]


def test_open_markets_lists_held_only():
    ex = FakeEx()
    t, _, _ = mk(ex)
    assert t.open_markets() == []
    run(t.execute(sig(), M()))
    assert t.open_markets() == ["BTC"]


# ---------------------------------------------------------- 通知盈虧金額與 %（v0.4.143）
BUY100 = {"side": "BUY", "qty": "100", "realizedPnl": "0", "commission": "5"}


def test_tp1_notice_has_profit_and_pct():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    _tp1_filled(ex, t)
    ex.trades = [BUY100, {"side": "SELL", "qty": "70", "realizedPnl": "700", "commission": "3.85"}]
    run(t.reconcile())
    m = [m for m in msgs if "TP1 成交" in m]
    assert len(m) == 1 and "已實現盈利 +691.15 U（+34.56%，以保證金 2,000 U 計）" in m[0]   # 100×100÷5


def test_stop_loss_notice_has_loss_and_pct():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig(status="CLOSED", exit_reason="SL")
    run(t.execute(sig(), M()))
    ex.pos = 0.0
    ex.trades = [BUY100, {"side": "SELL", "qty": "100", "realizedPnl": "-500", "commission": "4.75"}]
    run(t.reconcile())
    assert msgs[-1].startswith("🔴 實單出場") and "虧損 -509.75 U（-25.49%，" in msgs[-1]


def test_exit_after_tp1_reports_whole_trade():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    _tp1_filled(ex, t)
    ex.trades = [BUY100, {"side": "SELL", "qty": "70", "realizedPnl": "700", "commission": "3.85"}]
    run(t.reconcile())
    ex.pos = 0.0
    ex.trades.append({"side": "SELL", "qty": "30", "realizedPnl": "0", "commission": "1.5"})
    run(t.reconcile())
    assert "總盈利 +689.65 U（+34.48%，" in msgs[-1]


def test_missing_fills_never_shows_wrong_number():
    # 幣安成交紀錄還沒出現／查詢失敗：不寫假數字，保本止損照樣移
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    _tp1_filled(ex, t)
    ex.trades = [BUY100]
    run(t.reconcile())
    assert t.rows()[0]["be_moved"] == 1 and "暫時查不到" in msgs[-1] and " U" not in msgs[-1]
    ex.pos = 0.0
    run(t.reconcile())
    assert t.rows()[0]["status"] == "CLOSED" and "暫時查不到" in msgs[-1]


def test_manual_reduce_notice_has_pnl():
    ex = FakeEx()
    t, store, msgs = mk(ex)
    store.signal = lambda i: sig()
    run(t.execute(sig(), M()))
    ex.pos = 60.0
    ex.trades = [BUY100, {"side": "SELL", "qty": "40", "realizedPnl": "-80", "commission": "2"}]
    run(t.reconcile())
    assert "手動減倉" in msgs[-1] and "已實現虧損 -87.00 U（-4.35%，" in msgs[-1]


def test_fmt_num():
    from app.trader import fmt_num
    assert fmt_num(3611151.0) == "3,611,151" and fmt_num(0.012) == "0.012" and fmt_num(100.0) == "100"


# ---------------------------------------------------------- 面板今天已實現（v0.4.144）
def test_today_realized_counts_tp1_once():
    ex = FakeEx()
    t, store, _ = mk(ex)
    store.signal = lambda i: sig()
    _tp1_filled(ex, t)
    assert t.summary()["today_pnl_u"] == 0
    ex.trades = [BUY100, {"side": "SELL", "qty": "70", "realizedPnl": "700", "commission": "3.85"}]
    run(t.reconcile())
    assert t.rows()[0]["be_moved"] == 1
    assert t.summary()["today_pnl_u"] == pytest.approx(691.15)
    assert t.today_pnl() == 0                       # 風控用的數字不變：只算整筆結束
    run(t.reconcile())
    assert t.summary()["today_pnl_u"] == pytest.approx(691.15)
    ex.pos = 0.0
    ex.trades.append({"side": "SELL", "qty": "30", "realizedPnl": "0", "commission": "1.5"})
    run(t.reconcile())
    assert t.summary()["today_pnl_u"] == pytest.approx(689.65) == t.today_pnl()


def test_today_realized_backfills_trade_already_past_tp1():
    # 更新前就已過 TP1 的單（TOWNS）：更新後第一次對帳就補記，並記在實際成交那天
    ex = FakeEx()
    now = [1_766_000_000]
    t, store, _ = mk(ex)
    t.now_fn = lambda: now[0]
    store.signal = lambda i: sig()
    _tp1_filled(ex, t)
    run(t.reconcile())                              # 成交紀錄還沒齊 → 先不記
    assert t.rows()[0]["be_moved"] == 1 and t.summary()["today_pnl_u"] == 0
    ex.trades = [BUY100, {"side": "SELL", "qty": "70", "realizedPnl": "700", "commission": "3.85", "time": now[0] * 1000}]
    now[0] += 86400                                 # 隔天才補記到
    run(t.reconcile())
    assert t.summary()["today_pnl_u"] == 0          # 屬於昨天
    ex.pos = 0.0
    ex.trades.append({"side": "SELL", "qty": "30", "realizedPnl": "0", "commission": "1.5", "time": now[0] * 1000})
    run(t.reconcile())
    assert t.summary()["today_pnl_u"] == pytest.approx(-1.5)   # 今天只算後半段
    assert t.today_pnl() == pytest.approx(689.65)


# ---------------------------------------------------------- 跳過的單最後結果（v0.4.145）
def test_skipped_row_shows_paper_result_only():
    t, store, _ = mk(FakeEx(), funding=0.0008)
    run(t.execute(sig(), M()))
    row = t.rows()[0]
    assert row["status"] == "SKIPPED"
    assert t.skipped_result(row) == {"sim_status": "MISSING"}
    store.signal = lambda i: sig()
    assert t.skipped_result(row) == {"sim_status": "OPEN"}
    store.signal = lambda i: sig(status="CLOSED", exit_reason="SL", net_r=-1.02)
    x = t.skipped_result(row)
    assert x["sim_size_u"] == 10000 and x["sim_u"] == pytest.approx(-510)      # 止損 5% × 10,000 U × 1.02
    store.signal = lambda i: sig(status="CLOSED", exit_reason="TP3", net_r=2.0, stop=92.0)
    x = t.skipped_result(row)
    assert x["sim_size_u"] == 5000 and x["sim_u"] == pytest.approx(800)        # 止損 8% → 倉位減半
    store.signal = lambda i: sig(status="CLOSED", exit_reason="INVALID", net_r=0.0)
    assert t.skipped_result(row) == {"sim_status": "INVALID"}
    assert t.summary()["today_pnl_u"] == 0 and t.today_pnl() == 0
    assert t.skipped_result({**row, "status": "OPEN"}) == {}


# ---------------------------------------------------------- 兩個總盈虧（v0.4.150）
def test_totals_all_vs_done():
    t, store, _ = mk(FakeEx())

    def add(i, status, sig_status="CLOSED", net_r=None, stop=95.0, env=None, reason="SL", **kw):
        if i > 0:
            store.conn.execute(
                "INSERT INTO signals(id,uid,market,strategy,strategy_version,direction,tf,source,bar_ts,bar_close_ts,detected_at,"
                "mode,entry,stop,tp1,exit_plan,max_hold_bars,reasons,params,costs,status,net_r,exit_reason)"
                " VALUES(?,?,'BTC','macd_div','v','LONG','4h','binance',0,0,0,'live',100,?,110,'x',1,'[]','{}','{}',?,?,?)",
                (i, f"u{i}", stop, sig_status, net_r, reason))
        t._insert({"id": i, "market": "BTC", "direction": "LONG"}, "BTCUSDT", status, "", **{"env": env or t.env, **kw})

    assert t.totals()["all"]["n"] == t.totals()["done"]["n"] == 0
    add(1, "CLOSED", net_r=2.0, qty=50.0, entry=100.0, opened_at=1, pnl_u=480.0, fee_u=5.0)   # 模擬 2×5%×5,000＝+500
    add(2, "SKIPPED", net_r=-1.0)                                       # −5%×10,000＝−500
    add(3, "SKIPPED", net_r=-1.0, stop=92.0)                            # 止損 8% 減半：−8%×5,000＝−400
    add(4, "OPEN", sig_status="OPEN", qty=1.0, entry=100.0, opened_at=1)
    add(5, "ERROR", net_r=1.0, qty=100.0, entry=100.0, opened_at=1)     # 成交後立刻平倉，沒存損益：模擬 +500
    add(6, "CLOSED", net_r=0.0, reason="INVALID", qty=1.0, entry=100.0, opened_at=1, pnl_u=0.0, fee_u=0.0)
    add(7, "CLOSED", net_r=9.0, env="other", pnl_u=999.0, fee_u=1.0)    # 別的環境不算
    add(-8, "CLOSED", pnl_u=999.0, fee_u=1.0)                           # 演練單不算
    x = t.totals()
    assert {k: v for k, v in x["all"].items() if not k.startswith("alt")} == {"u": pytest.approx(100.0), "n": 4, "open": 1, "tp1": 0}
    assert {k: v for k, v in x["done"].items() if not k.startswith("alt")} == {"u": 480.0, "n": 1, "open": 1, "tp1": 0, "unknown": 2}

    # 已到 TP1、還沒結束（v0.4.151）：先算 TP1 那一段；出場後換成整筆結果，不重複
    from app.metrics import tp1_realized
    add(9, "SKIPPED", sig_status="OPEN")
    add(10, "OPEN", sig_status="OPEN", qty=50.0, entry=100.0, opened_at=1, orders={"booked": {"left": 25.0, "days": {"d1": 200.0, "d2": 40.0}}})
    store.conn.execute("UPDATE signals SET tp1_hit=1, exit_plan='half_tp1_trail' WHERE id IN (9,10)")
    part = tp1_realized(store.signal(9), t.s.costs)
    assert 0.04 < part < 0.05                                           # 一半部位 × 10%，扣成本
    x = t.totals()
    assert {k: v for k, v in x["all"].items() if not k.startswith("alt")} == {"u": pytest.approx(100.0 + part * 15000), "n": 4, "open": 1, "tp1": 2}
    assert {k: v for k, v in x["done"].items() if not k.startswith("alt")} == {"u": pytest.approx(720.0), "n": 1, "open": 1, "tp1": 1, "unknown": 2}
    row = next(r for r in t.rows() if r["signal_id"] == 9)
    assert t.skipped_result(row) == {"sim_status": "OPEN", "sim_tp1_u": pytest.approx(part * 10000), "sim_size_u": 10000}
    store.conn.execute("UPDATE signals SET status='CLOSED', net_r=1.0, exit_reason='BE' WHERE id IN (9,10)")
    store.conn.execute("UPDATE live_trades SET status='CLOSED', pnl_u=230, fee_u=5 WHERE signal_id=10")
    x = t.totals()
    assert {k: v for k, v in x["all"].items() if not k.startswith("alt")} == {"u": pytest.approx(100.0 + 500 + 250), "n": 6, "open": 1, "tp1": 0}
    assert {k: v for k, v in x["done"].items() if not k.startswith("alt")} == {"u": pytest.approx(710.0), "n": 2, "open": 1, "tp1": 0, "unknown": 2}


# ---------------------------------------------------------- v0.4.157：進場途中斷線的補救（使用者 2026-12-29）
class Flaky(FakeEx):
    """可以指定哪些請求斷線；late=True 表示幣安其實有收到，只是回覆沒回來。"""
    def __init__(self, lose=(), late=False, **kw):
        super().__init__(**kw)
        self.lose, self.late, self.entries, self.query_down = set(lose), late, {}, False

    async def __call__(self, method, path, params=None, signed=True):
        p = dict(params or {})
        if method == "GET" and path == "/fapi/v1/order":
            if self.query_down:
                raise BinanceError("連線失敗：ConnectTimeout")
            o = self.entries.get(p["origClientOrderId"])
            if o is None:
                raise BinanceError("Order does not exist.", code=-2013, status=400)
            return o
        kind = None
        if method == "POST" and path == "/fapi/v1/order" and "stopPrice" not in p:
            kind = "entry" if "newClientOrderId" in p else "close"
        elif method == "POST" and path == "/fapi/v1/algoOrder":
            kind = "sl" if p["type"] == "STOP_MARKET" else "tp"
        if kind in self.lose and not self.late:
            self.calls.append((method, path, p))
            raise BinanceError("連線失敗：ReadTimeout")
        if kind in ("sl", "tp") and self.late is False and self.past(p):
            raise BinanceError("Order would immediately trigger.", code=-2021, status=400)
        r = await super().__call__(method, path, params, signed)
        if kind == "entry":
            self.entries[p["newClientOrderId"]] = {**r, "status": "FILLED"}
        if kind in self.lose:
            raise BinanceError("連線失敗：ReadTimeout")
        return r

    def past(self, p):
        up = (p["type"] == "STOP_MARKET") == (p["side"] == "BUY")   # 往上碰到才觸發
        t = float(p["triggerPrice"])
        return self.mark >= t if up else self.mark <= t

    def types(self):
        return sorted(o["type"] for o in self.algos.values())


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr("app.trader.FILL_RETRY_S", 0)


FULL = ["STOP_MARKET", "TAKE_PROFIT_MARKET", "TAKE_PROFIT_MARKET"]


def start(ex, **kw):
    clock = [1_766_000_000]
    t, store, msgs = mk(ex)
    t.now_fn = lambda: clock[0]
    s = sig(**kw)
    store.signal = lambda i: s
    run(t.execute(s, M()))
    return t, msgs, clock, s


@pytest.mark.parametrize("dual", [False, True])
@pytest.mark.parametrize("late", [False, True])
def test_stop_and_close_both_lost_then_repaired(dual, late):
    ex = Flaky(lose={"sl", "close"}, dual=dual)
    ex.late = late
    if late:      # 止損其實有掛上；平倉則真的沒送到
        orig = ex.__class__.__call__
        async def call(method, path, params=None, signed=True):
            if path == "/fapi/v1/order" and method == "POST" and "newClientOrderId" not in params and "close" in ex.lose:
                raise BinanceError("連線失敗：ReadTimeout")
            return await orig(ex, method, path, params, signed)
        t, msgs, _, _ = start(call)
    else:
        t, msgs, _, _ = start(ex)
    assert ex.pos == 100 and t.rows()[0]["status"] == "OPEN" and "目前沒有止損" in msgs[-1]
    ex.lose.clear()
    run(t.reconcile())
    row = t.rows()[0]
    assert ex.types() == FULL and ex.pos == 100            # 不重複掛
    assert row["status"] == "OPEN" and row["tp1_qty"] == 70 and "setup" not in row["orders"]
    assert "止損已補掛" in msgs[-1]
    n = len(msgs)
    run(t.reconcile())
    assert ex.types() == FULL and len(msgs) == n           # 之後回到正常對帳
    tp1 = row["orders"]["tp1"]["id"]
    ex.algos.pop(tp1); ex.pos = 30.0; ex.mark = 111.0
    run(t.reconcile())
    assert t.rows()[0]["be_moved"] == 1 and "移到保本" in t.rows()[0]["reason"]


def test_repair_keeps_retrying_and_closes_when_price_past_stop():
    ex = Flaky(lose={"sl", "close"})
    t, msgs, _, _ = start(ex)
    for _ in range(3):
        run(t.reconcile())
        assert t.rows()[0]["status"] == "OPEN" and ex.pos == 100
    ex.lose.clear(); ex.mark = 90.0
    run(t.reconcile())
    assert ex.pos == 0 and not ex.algos and t.rows()[0]["status"] == "CLOSED" and "市價平倉" in t.rows()[0]["reason"]


def test_repair_when_signal_already_closed_just_exits():
    ex = Flaky(lose={"sl", "close"})
    t, _, _, s = start(ex)
    ex.lose.clear(); s["status"] = "CLOSED"; s["exit_reason"] = "RULE"
    run(t.reconcile())
    assert ex.pos == 0 and not ex.algos and t.rows()[0]["status"] == "CLOSED"


def test_repair_price_past_tp1_takes_partial_then_breakeven():
    ex = Flaky(lose={"sl", "close"})
    t, _, _, _ = start(ex)
    ex.lose.clear(); ex.mark = 112.0
    run(t.reconcile())
    assert ex.pos == 30
    run(t.reconcile())
    assert t.rows()[0]["be_moved"] == 1 and ex.types() == ["STOP_MARKET", "TAKE_PROFIT_MARKET"]


def test_stop_reply_lost_but_closed_leaves_no_orphan():
    ex = Flaky(lose={"sl"}, late=True)
    t, _, _, _ = start(ex)
    assert ex.pos == 0 and not ex.algos and t.rows()[0]["status"] == "ERROR" and not t._unconfirmed_rows()


def test_tp_lost_keeps_stop_and_repaired():
    ex = Flaky(lose={"tp"})
    t, msgs, _, _ = start(ex)
    assert ex.types() == ["STOP_MARKET"] and "止盈掛單失敗" in msgs[-1]
    ex.lose.clear()
    run(t.reconcile())
    assert ex.types() == FULL and "setup" not in t.rows()[0]["orders"]


def test_entry_reply_lost_confirmed_at_once():
    ex = Flaky(lose={"entry"}, late=True)
    t, msgs, _, _ = start(ex)
    assert t.rows()[0]["status"] == "OPEN" and ex.pos == 100 and ex.types() == FULL and "實單進場" in msgs[-1]


@pytest.mark.parametrize("restart", [False, True])
def test_entry_reply_lost_adopted_later(restart):
    ex = Flaky(lose={"entry"}, late=True)
    ex.query_down = True
    t, msgs, clock, s = start(ex)
    assert t.rows()[0]["status"] == "ERROR" and "待確認" in msgs[-1] and not ex.algos
    if restart:   # 程式重啟：只靠資料庫裡的紀錄
        store = t.store
        t = Trader(S(), store, http=ex, public=t.public, notify=msgs.append, now_fn=lambda: clock[0])
    run(t.execute(sig(id=2), M()))            # 還沒確認前，同一個幣不會再開
    assert ex.pos == 100 and "已經有實單部位" in t.rows()[0]["reason"]
    run(t.reconcile())                        # 還是查不到 → 等
    assert ex.pos == 100 and not ex.algos
    ex.query_down = False; clock[0] += 600
    run(t.reconcile())
    row = t.rows()[1]
    assert row["status"] == "OPEN" and row["qty"] == 100 and row["entry"] == 100 and ex.types() == FULL
    assert sum(1 for m, p, q in ex.calls if m == "POST" and "newClientOrderId" in q) == 1   # 沒有重複進場


def test_entry_never_arrived_is_settled_after_wait():
    ex = Flaky(lose={"entry"})
    t, msgs, clock, _ = start(ex)
    run(t.reconcile())
    assert t._unconfirmed_rows()              # 剛送出，先不下定論
    clock[0] += 61
    run(t.reconcile())
    assert not t._unconfirmed_rows() and t.rows()[0]["status"] == "ERROR" and "沒有成交" in msgs[-1]
    assert ex.pos == 0 and not ex.algos


def test_entry_rejected_is_not_treated_as_unconfirmed():
    class Rej(FakeEx):
        async def __call__(self, method, path, params=None, signed=True):
            if method == "POST" and path == "/fapi/v1/order":
                raise BinanceError("bad", code=-1111, status=400)
            return await super().__call__(method, path, params, signed)
    t, _, _, _ = start(Rej())
    assert t.rows()[0]["status"] == "ERROR" and not t._unconfirmed_rows()


def test_close_all_includes_unconfirmed_entry():
    ex = Flaky(lose={"entry"}, late=True)
    ex.query_down = True
    t, _, _, _ = start(ex)
    ex.query_down = False
    assert run(t.close_all()) == 1 and ex.pos == 0
