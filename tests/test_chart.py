"""幣種圖表頁資料。"""
from app.chart import chart_payload
from app.sources.demo import synthetic_series

NOW = 1_780_000_000


def _sig(c, status="OPEN", mode="live"):
    return {"id": 1, "strategy": "supertrend", "direction": "LONG", "entry": c.close, "stop": c.close * 0.97,
            "tp1": c.close * 1.03, "tp2": None, "tp3": None, "status": status, "exit_reason": None, "tp1_hit": False,
            "best_tp": 0, "net_r": None, "gross_r": None, "cost_r": None, "bar_ts": c.ts - 14400,
            "bar_close_ts": c.ts, "exit_ts": None, "params": {"paper": True}, "tf": "4h", "mode": mode}


def test_chart_payload_all_timeframes():
    c4 = synthetic_series("BTC", "4h", NOW)[-3000:]
    c1 = synthetic_series("BTC", "1h", NOW)[-1200:]
    for tf in ("4h", "1h", "1d"):
        d = chart_payload(tf, c4, c1, [_sig(c4[-10])], 150, NOW, {"supertrend": "超級趨勢"})
        assert len(d["candles"]) == 150 and len(d["macd"]["hist"]) == 150
        assert d["summary"]["self"]["text"] and d["summary"]["higher"]["tf_name"]
        assert d["current"] and d["signals"][0]["i"] is not None
    d = chart_payload("4h", c4, c1, [_sig(c4[-10])], 150, NOW, {})
    assert d["signals"][0]["i"] == 150 - 11   # 標在訊號 K 線（收盤＝進場）


def test_chart_vegas_lines_match_strategy():
    """圖上均線＝Vegas 策略用的 EMA；只在 4 小時圖；資料不足為 None。"""
    from app.indicators import ema
    c4 = synthetic_series("BTC", "4h", NOW)[-3000:]
    c1 = synthetic_series("BTC", "1h", NOW)[-1200:]
    v = chart_payload("4h", c4, c1, [], 150, NOW, {})["vegas"]
    assert list(v) == ["12", "144", "169", "576", "676"]
    closes = [c.close for c in c4]
    for k, line in v.items():
        assert line == ema(closes, int(k))[-150:] and None not in line
    assert chart_payload("1h", c4, c1, [], 150, NOW, {})["vegas"] is None
    assert chart_payload("1d", c4, c1, [], 150, NOW, {})["vegas"] is None
    short = chart_payload("4h", c4[-300:], [], [], 150, NOW, {})["vegas"]
    assert set(short["676"]) == {None} and short["144"][-1] is not None


def test_chart_backtest_signal_not_current():
    c4 = synthetic_series("BTC", "4h", NOW)[-3000:]
    d = chart_payload("4h", c4, [], [_sig(c4[-10], mode="backtest")], 150, NOW, {})
    assert not d["current"] and d["signals"]


def test_backtest_summary_experimental_rows_counted(tmp_path):
    """已移除的策略（纏論）在舊報告裡的交易不出現在回測表與合計。"""
    import json
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.backtest import CODE_VERSION
    from app.config import Settings
    from app.store import Store
    from app.strategies import BACKTEST_PLAN
    s = Settings(data_dir=str(tmp_path), demo_mode=True, sources=("demo",))
    st = Store(s.db_path)
    tr = lambda k, tf, r: {"strategy": k, "tf": tf, "market": "BTC", "direction": "LONG", "bar_close_ts": 1, "exit_ts": 2,
                           "net_r": r, "gross_r": r, "risk_pct": 2.0, "oos": False, "tp1_hit": r > 0, "best_tp": 1 if r > 0 else 0, "ambiguous": False, "exit_reason": "TP" if r > 0 else "STOP"}
    rep = {"code_version": CODE_VERSION, "rows": [],
           "summary": [{"strategy": k, "tf": tf, "verdict": "未通過"} for k, tf in BACKTEST_PLAN],
           "trades": [tr("chan_1h", "1h", -1.0)] * 40 + [tr("supertrend", "4h", -1.0)] * 5 + [tr("vegas_vol", "4h", 1.0)] * 7 + [tr("macd_div", "4h", 1.0)] * 10,
           "r013": {"exit_compare": {"rows": [{"strategy": k, "rows": []} for k in ("macd_div", "vegas_vol", "supertrend", "model_f", "all")]}}}
    st.set_meta("backtest_report", json.dumps(rep))
    with TestClient(create_app(s, start_scheduler=False)) as cl:
        d = cl.get("/api/summary?mode=backtest").json()
        ov = cl.get("/api/overview").json()
        bt = cl.get("/api/backtest").json()["report"]
    assert {x["strategy"] for x in bt["summary"]} == {"macd_div"}
    assert [x["strategy"] for x in bt["r013"]["exit_compare"]["rows"]] == ["macd_div"]
    # v0.4.168：主幣停用的策略（含雷達小幣還在用的 Vegas＋量能）都不列；策略清單仍有 Vegas（雷達小幣在用）
    assert set(d["by_strategy"]) == {"macd_div"} and d["by_strategy"]["macd_div"]["closed"] == 10
    assert set(ov["live_strategies"]) == set(ov["paper_strategies"]) == {"vegas_vol", "macd_div", "utbot", "five_bar"}
    assert "vegas_vol" in ov["core_off"] and "macd_div" not in ov["core_off"]   # 網頁不拿主幣回測結論標示 Vegas
    assert d["summary"]["closed"] == 10


def test_backtest_market_choices_and_validation(tmp_path):
    """使用者 2026-12-13：回測幣種可勾選；黃金、原油不在選單；預設全部。"""
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.config import Settings
    s = Settings(data_dir=str(tmp_path), demo_mode=True, sources=("demo",))
    with TestClient(create_app(s, start_scheduler=False)) as cl:
        d = cl.get("/api/backtest/status").json()
        assert {"BTC", "ETH", "SOL", "XRP", "NEAR", "AAVE", "AVAX", "LTC", "LINK"} <= set(d["choices"])
        assert "XAU" not in d["choices"] and "CL" not in d["choices"]
        assert d["default_markets"] == d["choices"]
        assert cl.post("/api/backtest/run", json={"markets": ["XAU"]}).status_code == 400
        assert cl.post("/api/backtest/run", json={"markets": []}).status_code == 400
