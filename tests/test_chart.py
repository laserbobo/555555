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


def test_chart_backtest_signal_not_current():
    c4 = synthetic_series("BTC", "4h", NOW)[-3000:]
    d = chart_payload("4h", c4, [], [_sig(c4[-10], mode="backtest")], 150, NOW, {})
    assert not d["current"] and d["signals"]
