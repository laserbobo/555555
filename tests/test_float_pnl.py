"""v0.4.45：持倉中訊號的即時浮動損益（與結算規則一致：分批出場、手續費、滑價、資金費率）。"""
from app.config import CostModel
from app.metrics import float_pnl

C = CostModel(fee_rate=0.0005, slippage_rate=0.0002, funding_rate_8h=0.0001)
ZERO = CostModel(fee_rate=0, slippage_rate=0, funding_rate_8h=0)
T0 = 1_780_000_000


def sig(**kw):
    base = {"direction": "LONG", "entry": 100.0, "stop": 95.0, "tp1": 110.0, "tp1_hit": False,
            "exit_plan": "half_tp1_be_tp3", "bar_close_ts": T0}
    base.update(kw)
    return base


def test_long_and_short_sign():
    assert abs(float_pnl(sig(), 102.0, T0, ZERO)["float_r"] - 0.02) < 1e-9
    assert abs(float_pnl(sig(), 97.0, T0, ZERO)["float_r"] + 0.03) < 1e-9
    s = sig(direction="SHORT", stop=105.0, tp1=90.0)
    assert abs(float_pnl(s, 97.0, T0, ZERO)["float_r"] - 0.03) < 1e-9   # 做空價格跌＝賺
    assert abs(float_pnl(s, 101.0, T0, ZERO)["float_r"] + 0.01) < 1e-9


def test_costs_match_settlement_formula():
    f = float_pnl(sig(), 102.0, T0 + 16 * 3600, C)   # 持有 16 小時＝2 次資金費率
    side = 0.0007
    expect_cost = (100 * side + 102 * side + 100 * 0.0001 * 2) / 100
    assert abs(f["float_cost"] - expect_cost) < 1e-9
    assert abs(f["float_r"] - (0.02 - expect_cost)) < 1e-9
    assert f["realized"] is None
    # 現價＝進場價：浮動是負的（成本）
    assert float_pnl(sig(), 100.0, T0, C)["float_r"] < 0


def test_tp1_half_realized_plus_half_floating():
    # 有 TP2 的單（2026-12-10 起）：TP1 已出 70%，其餘 30% 浮動
    f = float_pnl(sig(tp1_hit=True), 104.0, T0, ZERO)
    assert abs(f["float_r"] - (0.7 * 0.10 + 0.3 * 0.04)) < 1e-9
    assert abs(f["realized"] - 0.07) < 1e-9 and f["tp1_frac"] == 0.7
    # 沒有 TP2 的方案仍是一半
    f3 = float_pnl(sig(tp1_hit=True, exit_plan="half_tp1_trail"), 104.0, T0, ZERO)
    assert abs(f3["float_r"] - (0.5 * 0.10 + 0.5 * 0.04)) < 1e-9 and f3["tp1_frac"] == 0.5
    # 全部在 TP 出場的方案不會有「已出一半」
    f2 = float_pnl(sig(tp1_hit=True, exit_plan="full_at_tp2"), 104.0, T0, ZERO)
    assert abs(f2["float_r"] - 0.04) < 1e-9 and f2["realized"] is None


def test_no_price():
    assert float_pnl(sig(), None, T0, C) is None


def test_api_open_returns_live_float(tmp_path):
    import time
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.config import Settings
    from app.store import Store
    s = Settings(data_dir=str(tmp_path), demo_mode=True, sources=("demo",))
    app = create_app(s, start_scheduler=False)
    store: Store = app.state.store
    now = int(time.time())
    store.set_market_status("BTC", {"source": "demo", "ticker": {"price": 50000.0}, "checked_at": now}, now)
    for i, (paper, d) in enumerate(((True, "LONG"), (False, "SHORT"))):
        store.insert_signal({"uid": f"t{i}", "market": "BTC", "strategy": "supertrend", "strategy_version": "x",
                             "direction": d, "tf": "4h", "source": "demo", "bar_ts": now - 14400 * (i + 1),
                             "bar_close_ts": now - 3600, "detected_at": now + 10, "mode": "live",
                             "entry": 49000.0, "stop": 48000.0 if d == "LONG" else 50000.0, "tp1": 51000.0, "tp2": None,
                             "tp3": None, "exit_plan": "half_tp1_be_tp3", "max_hold_bars": 30, "reasons": [],
                             "params": {"paper": paper}, "costs": {}})
    with TestClient(app) as cl:
        d = cl.get("/api/open").json()
    assert len(d["positions"]) == 1                     # 只有模擬單進持倉表
    assert len(d["floats"]) == 2                        # 最近訊號表：所有進行中訊號都有浮動值
    p = d["positions"][0]
    assert p["price"] and p["float_r"] is not None and p["float_cost"] > 0


def test_signal_detail_funding_line(tmp_path):
    """v0.4.86：詳情視窗資金費率列（與 Telegram 同一段文字）；沒有費率資料就空字串。"""
    import time
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.config import Settings
    s = Settings(data_dir=str(tmp_path), demo_mode=True, sources=("demo",))
    app = create_app(s, start_scheduler=False)
    store = app.state.store
    now = int(time.time())
    ids = []
    for i, m in enumerate(("BTC", "ETH")):
        ids.append(store.insert_signal({"uid": f"f{i}", "market": m, "strategy": "supertrend", "strategy_version": "x",
                                        "direction": "SHORT", "tf": "4h", "source": "demo", "bar_ts": now - 14400,
                                        "bar_close_ts": now - 3600, "detected_at": now + 10, "mode": "live",
                                        "entry": 50000.0, "stop": 51000.0, "tp1": 49000.0, "tp2": None, "tp3": None,
                                        "exit_plan": "half_tp1_be_tp3", "max_hold_bars": 30, "reasons": [],
                                        "params": {}, "costs": {}}))
    store.set_market_status("BTC", {"source": "demo", "flow": {"funding_last": 0.0001, "funding_interval_h": 4},
                                    "checked_at": now}, now)
    with TestClient(app) as cl:
        a = cl.get(f"/api/signals/{ids[0]}").json()
        b = cl.get(f"/api/signals/{ids[1]}").json()
    assert a["funding"].startswith("+0.0100%（每 4 小時結算，多方付給空方）")
    assert "這筆每期收約 1.5 U" in a["funding"]
    assert b["funding"] == ""


def test_tp1_realized_matches_float_pnl_realized():
    from types import SimpleNamespace
    from app.metrics import float_pnl, tp1_realized
    costs = SimpleNamespace(fee_rate=0.0005, slippage_rate=0.0005, funding_rate_8h=0.0001)
    sg = {"entry": 100.0, "stop": 95.0, "tp1": 110.0, "direction": "LONG", "tp1_hit": True,
          "exit_plan": None, "bar_close_ts": 0}
    assert tp1_realized(sg, costs) == float_pnl(sg, 105.0, 3600, costs)["realized"]
    assert tp1_realized(dict(sg, tp1_hit=False), costs) is None
