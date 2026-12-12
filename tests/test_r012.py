"""R012（Fiapp 概念，自行設計）：波動錐、目標價概率、行情狀態、日線共振、假突破。"""
import math
import random

from app import r012
from app.indicators import Candle
from tests.helpers import bars

TF = 14400


def walk(n, seed=1, drift=0.0, vol=0.01, start=100.0):
    rnd = random.Random(seed)
    p, out = start, []
    for _ in range(n):
        p *= math.exp(drift + rnd.gauss(0, vol))
        out.append(p)
    return out


def test_cone_no_lookahead_and_ordered():
    c = bars(walk(900), spread=0.2)
    i = 800
    a = r012.cone_at(c, i)
    changed = c[: i + 1] + [Candle(x.ts, x.open, x.high * 3, x.low / 3, x.close * 2, x.volume) for x in c[i + 1:]]
    b = r012.cone_at(changed, i)
    assert a == b                                    # 未來 K 線改變不影響當下的錐
    assert a["p2"] < a["p16"] < a["p50"] < a["p84"] < a["p97"]


def test_cone_calibration_close_to_nominal_on_random_walk():
    c = bars(walk(4000, seed=3), spread=0.1)
    cal = r012.cone_calibration("X", c)
    assert cal["n"] > 300
    assert 0.6 < cal["cov68"] < 0.76 and 0.9 < cal["cov95"] < 0.99


def test_touch_odds_monotonic():
    c = bars(walk(900, seed=5), spread=0.3)
    ex = r012._excursions(c)
    near = r012.touch_odds(ex, 850, "LONG", 0.5, "tp")
    far = r012.touch_odds(ex, 850, "LONG", 10.0, "tp")
    assert 0 <= far <= near <= 1
    assert r012.touch_odds(ex, 50, "LONG", 1.0, "tp") is None   # 樣本不足


def test_regime_trend_and_range():
    up = bars([100 * 1.004 ** k for k in range(700)], spread=0.05)
    assert r012.regime_series(up)[-1] in ("趨勢多", "高波動")
    rng = bars([100 + (1 if k % 2 else -1) * 0.5 for k in range(700)], spread=0.2)
    assert r012.regime_series(rng)[-1] == "震盪"


def test_daily_bias_uses_closed_days_only():
    c = bars([100 * 1.01 ** k for k in range(600)], start=1_700_006_400 - 1_700_006_400 % 86400)
    ser = r012.daily_bias_series(c)
    assert r012.bias_at(ser, c[-1].ts) == "LONG"
    assert r012.bias_at(ser, c[0].ts) is None


def test_fakeout_detection():
    flat = [100.0 + (0.3 if k % 2 else -0.3) for k in range(40)]
    fake = flat + [105, 99, 99.5, 100, 100, 100, 100, 100, 100, 100, 100]
    true = flat + [105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115]
    ef = [e for e in r012.breakout_events(bars(fake, spread=0.1)) if e["type"] == "breakout" and e["side"] == "up"]
    et = [e for e in r012.breakout_events(bars(true, spread=0.1)) if e["type"] == "breakout" and e["side"] == "up"]
    assert ef and ef[0]["fake"] is True
    assert et and et[0]["fake"] is False
    s = r012.fakeout_study("X", bars(true, spread=0.1), 0.0014)
    assert s["B"] and s["A"][0] > 0


def test_annotate_and_report():
    c = bars(walk(1200, seed=7), spread=0.3)
    trades = [{"bar_close_ts": c[k].ts + TF, "direction": "LONG" if k % 2 else "SHORT", "net_r": 1.0 if k % 3 else -1.0,
               "risk_pct": 2.0, "tp1_pct": 3.0, "market": "X"} for k in range(700, 1100, 7)]
    r012.annotate("X", c, trades)
    assert all("r012" in t for t in trades)
    rep = r012.report({("s", "4h"): trades}, [("s", "4h")], {"s": "S"}, [], [], [])
    row = rep["strategies"][0]
    assert sum(g["n"] for g in row["regime"]) == len(trades)
    assert sum(g["n"] for g in row["daily"]) == len(trades)
    assert sum(y["n"] for y in row["yearly"]) == len(trades)
    assert rep["strategies"][-1]["strategy"] == "all"


def test_filter_signals_use_only_past():
    from types import SimpleNamespace as NS
    c = bars(walk(1200, seed=9), spread=0.3)
    sigs = [NS(bar_index=k, direction="LONG" if k % 2 else "SHORT") for k in range(300, 1100, 5)]
    a = r012.filter_signals(c, sigs)
    assert len(a["base"]) == len(sigs)
    assert set(map(id, a["both"])) <= set(map(id, a["no_daily_against"])) & set(map(id, a["no_high_vol"]))
    # 改掉第 1000 根以後的資料，不影響第 1000 根以前訊號的過濾結果
    c2 = c[:1001] + [Candle(x.ts, x.open, x.high * 2, x.low / 2, x.close * 1.5, x.volume) for x in c[1001:]]
    b = r012.filter_signals(c2, sigs)
    for k in r012.FILTERS:
        assert [s.bar_index for s in a[k] if s.bar_index <= 1000] == [s.bar_index for s in b[k] if s.bar_index <= 1000]


def test_filter_compare_shape():
    ts = [{"bar_close_ts": 1_600_000_000 + k * 86400 * 20, "exit_ts": 1_600_000_000 + k * 86400 * 20 + 3600,
           "net_r": 1.0 if k % 2 else -1.0, "risk_pct": 1.0} for k in range(100)]
    runs = {("s", fk): ts for fk in r012.FILTERS}
    out = r012.filter_compare(runs, ["s"], {"s": "S"})
    assert out[-1]["strategy"] == "all"
    row = out[0]["rows"][0]
    assert row["early"]["n"] + row["late"]["n"] == row["all"]["n"] == 100
    assert row["all"]["max_dd"] <= 0


def test_live_rule_filters():
    def t(k, score, daily, regime, skip=False):
        return {"bar_close_ts": 1_700_000_000 + k * 86400, "exit_ts": 1_700_000_000 + k * 86400 + 3600, "net_r": 1.0,
                "risk_pct": 1.0, "confirm": {"skip": skip, "net_r": 2.0, "risk_pct": 1.0, "score": score,
                                             "exit_ts": 1_700_000_000 + k * 86400 + 7200},
                "r012": {"daily": daily, "regime": regime}}
    ts = [t(1, 95, "同向", "震盪"), t(2, 80, "同向", "震盪"), t(3, 92, "逆向", "震盪"), t(4, 99, "同向", "高波動"),
          t(5, 99, "同向", "震盪", skip=True)]
    out = r012.live_rule_filters(ts, 90, "超級趨勢")
    n = {r["filter"]: r["all"]["n"] for r in out["rows"]}
    assert n == {"base": 3, "no_daily_against": 2, "no_high_vol": 2, "both": 1}
    assert abs(out["rows"][0]["all"]["total"] - 3 * 2.0 * 0.01) < 1e-9   # 用 1H 確認版的損益
    assert r012.live_rule_filters(ts, None, "x") is None
