from app import r014
from app.indicators import Candle

H4 = 14400
H1 = 3600


def test_pivots_and_daily():
    c = [Candle(i * H4, 10, 10 + (5 - abs(i - 5)), 9, 10, 1) for i in range(11)]
    hi, lo = r014.pivots(c)
    assert hi == [5]
    d = r014.daily(c)
    assert len(d) == 2 and d[0].high == max(x.high for x in c[:6])


def _trend(n, step, base=100.0, tf=H4):
    return [Candle(i * tf, base + i * step, base + i * step + 1, base + i * step - 1, base + i * step + 0.5, 10, 6)
            for i in range(n)]


def test_classify_uptrend_has_trend_and_grade():
    c4 = _trend(400, 0.5)
    h1 = _trend(1600, 0.125, tf=H1)
    x = r014.Ctx(c4, h1)
    bi = 390
    k = (bi + 1) * 4
    t = {"bar_index": bi, "h1_known": k, "direction": "LONG", "entry": c4[bi].close, "stop": c4[bi].close - 5,
         "entry_ts": h1[k].ts, "exit_ts": h1[k].ts + 3600, "net_r": 1.0, "risk_pct": 2.0,
         "strategy": "s", "market": "BTC"}
    g = r014.classify(t, x)
    assert g["trend"] is True and g["grade"] in r014.GRADES
    t2 = dict(t, direction="SHORT", stop=c4[bi].close + 5)
    assert r014.classify(t2, x)["trend"] is False


def test_report_separates():
    ts = []
    for i in range(80):
        hi = i % 2 == 0
        ts.append({"strategy": "s", "market": "BTC", "entry_ts": i * 100, "exit_ts": i * 100 + 50,
                   "net_r": 1.0 if hi else -0.5, "risk_pct": 2.0,
                   "r014": {"n": 3 if hi else 0, "grade": "A+" if hi else "C", "trend": hi, "loc": hi,
                            "confirm": hi, "room": True, "eff_src": "taker"}})
    rep = r014.report(ts, {"s": "S"})
    assert rep["rows"][0]["separates"] and rep["rows"][-1]["strategy"] == "all"
    assert rep["rows"][0]["grades"][0]["n"] == 40
