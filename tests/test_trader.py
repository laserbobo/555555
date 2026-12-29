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
            return {"total": len(self.algos), "orders": [{"algoId": k} for k in self.algos]}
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


def S(**kw):
    base = Settings(data_dir="/tmp", trade_enabled=True, binance_api_key="k", binance_api_secret="s")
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
    run(t.execute(sig(market="PEPE", strategy="vegas_vol", stop=94.0), Radar()))
    assert t.rows()[0]["status"] == "OPEN" and ex.pos == 50 and "1,000 U" in msgs[-1]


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
    assert t.summary()["radar_strategy_names"] == ["Vegas＋量能出場", "F 單邊趨勢延續"]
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
    assert load_settings().trade_radar_strategies == ("vegas_vol", "model_f")
    monkeypatch.setenv("TRADE_RADAR_STRATEGIES", "vegas_vol")
    assert load_settings().trade_radar_strategies == ("vegas_vol",)


def test_radar_vegas_vol_trades_with_2000_margin():
    ex = FakeEx()
    t, _, msgs = mk(ex)
    rid = run(t.execute(sig(market="PEPE", strategy="vegas_vol"), Radar()))
    r = t.rows()[0]
    assert rid and r["status"] == "OPEN" and r["symbol"] == "PEPEUSDT"
    assert ex.pos == 100   # 2000 U × 5 倍 / 100
    assert "2,000 U" in msgs[-1]


def test_radar_ignores_mtf_but_core_does_not():
    # 使用者 2026-12-21：小幣不看多周期共振；主幣要 ≥ 2/4
    low = {"paper": True, "mtf": {"n": 1, "of": 4}, "cvd": {"word": "中性"}}
    ex = FakeEx()
    t, _, _ = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="vegas_vol", params=low), Radar()))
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
    run(t.execute(sig(market="PEPE", strategy="vegas_vol", direction=direction, params=p, **px), Radar()))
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
    for market, strategy, m, ok, cap in (("PEPE", "vegas_vol", Radar(), radar_ok, "0.05%"),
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
    for market, strategy, m in (("PEPE", "vegas_vol", Radar()), ("BTC", "macd_div", M())):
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
    assert run(t.execute(sig(market="PEPE", strategy="vegas_vol"), Radar())) is None and t.rows() == []


def test_radar_not_listed_or_not_trading_skipped():
    for sym in ("NOPEUSDT", "DEADUSDT"):
        ex = FakeEx()
        t, _, _ = mk(ex)

        class R(Radar):
            symbols = {"binance": sym}
        run(t.execute(sig(market=sym[:-4], strategy="vegas_vol"), R()))
        r = t.rows()[0]
        assert r["status"] == "SKIPPED" and sym in r["reason"] and ex.pos == 0


def test_radar_qty_over_max_or_coarse_tick_skipped():
    ex = FakeEx()
    ex.max_qty = "10"
    t, _, _ = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="vegas_vol"), Radar()))
    assert t.rows()[0]["status"] == "SKIPPED" and "上限" in t.rows()[0]["reason"] and ex.pos == 0
    ex = FakeEx()
    ex.tick = "1"
    t, _, _ = mk(ex)
    run(t.execute(sig(market="PEPE", strategy="vegas_vol"), Radar()))
    assert t.rows()[0]["status"] == "SKIPPED" and "精度" in t.rows()[0]["reason"] and ex.pos == 0


def test_watchlist_not_traded():
    class W(Radar):
        kind = "watch"
    ex = FakeEx()
    t, _, _ = mk(ex)
    assert run(t.execute(sig(market="PEPE", strategy="vegas_vol"), W())) is None and ex.calls == []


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
    assert run(t.execute(sig(market="PEPE", strategy="vegas_vol"), Radar())) and t.rows()[0]["status"] == "OPEN"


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
    assert x["all"] == {"u": pytest.approx(100.0), "n": 4, "open": 1, "tp1": 0}
    assert x["done"] == {"u": 480.0, "n": 1, "open": 1, "tp1": 0, "unknown": 2}

    # 已到 TP1、還沒結束（v0.4.151）：先算 TP1 那一段；出場後換成整筆結果，不重複
    from app.metrics import tp1_realized
    add(9, "SKIPPED", sig_status="OPEN")
    add(10, "OPEN", sig_status="OPEN", qty=50.0, entry=100.0, opened_at=1, orders={"booked": {"left": 25.0, "days": {"d1": 200.0, "d2": 40.0}}})
    store.conn.execute("UPDATE signals SET tp1_hit=1, exit_plan='half_tp1_trail' WHERE id IN (9,10)")
    part = tp1_realized(store.signal(9), t.s.costs)
    assert 0.04 < part < 0.05                                           # 一半部位 × 10%，扣成本
    x = t.totals()
    assert x["all"] == {"u": pytest.approx(100.0 + part * 15000), "n": 4, "open": 1, "tp1": 2}
    assert x["done"] == {"u": pytest.approx(720.0), "n": 1, "open": 1, "tp1": 1, "unknown": 2}
    row = next(r for r in t.rows() if r["signal_id"] == 9)
    assert t.skipped_result(row) == {"sim_status": "OPEN", "sim_tp1_u": pytest.approx(part * 10000), "sim_size_u": 10000}
    store.conn.execute("UPDATE signals SET status='CLOSED', net_r=1.0, exit_reason='BE' WHERE id IN (9,10)")
    store.conn.execute("UPDATE live_trades SET status='CLOSED', pnl_u=230, fee_u=5 WHERE signal_id=10")
    x = t.totals()
    assert x["all"] == {"u": pytest.approx(100.0 + 500 + 250), "n": 6, "open": 1, "tp1": 0}
    assert x["done"] == {"u": pytest.approx(710.0), "n": 2, "open": 1, "tp1": 0, "unknown": 2}
