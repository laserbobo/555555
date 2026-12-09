"""gates-v2（外部修訂提案，2026-12-09）與上線前驗證（改前／改後對照、波段樣本）。"""
from types import SimpleNamespace

from app.backtest import assign_waves, prelaunch
from app.indicators import atr
from app.sources.demo import synthetic_series
from app.state import (LIVE_GATES, grade_in, grade_signal, grade_signal_v1, grade_signal_v2,
                       space_check, zone_tol)

CS = synthetic_series("BTC", "4h", 1_780_000_000)[-1500:]


def _sig(entry, stop, tp1, tp2=None, tp3=None, plan="tp1_tp2"):
    return SimpleNamespace(entry=entry, stop=stop, tp1=tp1, tp2=tp2, tp3=tp3, exit_plan=plan)


def test_live_default_is_v2_two_levels():
    from app.state import notify_level
    assert LIVE_GATES == "v2"
    g = grade_signal(CS, "LONG", "vegas_vol")
    assert g["gates_version"] == "gates-v2" and g["grade"] in ("A", "B1", "B2", "C", "空間不足")
    assert g["grade_v1"] in ("A", "B", "C") and g["shadow"]["gates_version"] == "gates-v1"
    assert grade_signal(CS, "LONG", "vegas_vol", gates="v1")["gates_version"] == "gates-v1"
    assert [notify_level(x) for x in ("A", "B1", "B2", "C", "空間不足")] == ["通知"] * 3 + ["不通知"] * 2


def test_zone_tol_only_widens_under_v2():
    z = {"sources": ["日線擺動低點"]}
    assert zone_tol(z, "v1") == 0.5 and zone_tol(z, "v2") == 1.0
    assert zone_tol({"sources": ["4H 擺動點"]}, "v2") == 0.5


def test_space_gate():
    p = CS[-1].close
    a = atr(CS[-400:], 14)[-1]
    assert space_check(CS, "LONG", _sig(p, p - a, p + 0.5 * a, p + 2 * a))[0] is False      # TP1 < 1R
    ok, t = space_check(CS, "LONG", _sig(p, p - a, p + 1.1 * a))                              # 最遠 < 1.5R
    assert ok is False and "最遠" in t
    assert "< 1.5R" not in space_check(CS, "LONG", _sig(p, p - a, p + 1.1 * a, plan="half_tp1_trail"))[1]
    assert "止損" in space_check(CS, "LONG", _sig(p, p * 0.8, p * 1.3, p * 1.5))[1]
    assert grade_signal_v2(CS, "LONG", "macd_div", sig=_sig(p, p - a, p + 1.1 * a))["grade"] == "空間不足"


def test_v1_keeps_old_auto_pass_for_breakout_models():
    assert grade_signal_v1(CS, "LONG", "model_f")["location_ok"] is True
    p = CS[-1].close
    a = atr(CS[-400:], 14)[-1]
    assert grade_signal_v2(CS, "LONG", "model_f", break_level=p - 3 * a)["location_ok"] is False


def test_grade_in_maps_b():
    assert grade_in("B1", ("A", "B")) and grade_in("B2", ("A", "B"))
    assert not grade_in("B1", ("A",)) and not grade_in("空間不足", ("A", "B")) and not grade_in(None, ("A",))


def _t(ts, d="LONG", m="BTC", tp1=True, g1="A", g2="A", exit_ts=None):
    return {"market": m, "direction": d, "bar_close_ts": ts, "exit_ts": exit_ts or ts + 3600,
            "tp1_hit": tp1, "net_r": 1.0 if tp1 else -1.0, "grade_v1": g1, "grade_v2": g2,
            "v2_loc_wide": False, "v2_turning": False}


def test_same_wave_is_one_sample():
    day = 86400
    ts = [_t(0), _t(day), _t(2 * day), _t(20 * day), _t(day, d="SHORT"), _t(day, m="ETH")]
    w = assign_waves(ts)
    assert w[id(ts[0])] == w[id(ts[1])] == w[id(ts[2])]
    assert len({w[id(t)] for t in ts}) == 4


def test_prelaunch_suggests_merge_when_a_and_b_similar():
    day = 86400
    ts = []
    for i in range(80):
        ts.append(_t(i * 10 * day, tp1=i % 2 == 0, g1="A", g2="A"))
        ts.append(_t(i * 10 * day, m="ETH", tp1=i % 2 == 1, g1="B", g2="B1"))
    pl = prelaunch(ts)
    assert pl["v1"]["A"]["n"] == 80 and pl["v2"]["B1"]["n"] == 80
    assert pl["v2"]["A"]["waves"] == 80
    assert pl["suggest_merge"] is True and pl["volume"]["v2_ab"]["n"] == 160


def test_turning_early_triggers_when_vegas_not_aligned_yet():
    from app.state import swings, structure_trend, trend_state, turning_early, vegas_regime
    hits = 0
    for i in range(1500, len(CS_FULL), 12):
        c = CS_FULL[:i]
        h, l = swings(c[-180:])
        st = structure_trend(h, l)
        vg = vegas_regime([x.close for x in c[-1400:]])
        if st and not vg and turning_early(c, st):
            assert trend_state(c) == (st, "轉折初期")
            hits += 1
    assert hits > 0


CS_FULL = synthetic_series("BTC", "4h", 1_780_000_000)


def test_wb_score_and_1h_confirm_on_aligned_data():
    import collections
    from app.backtest import simulate
    from app.config import Settings
    from app.indicators import Candle
    from app.score import score_signal
    h1 = synthetic_series("ETH", "1h", 1_780_000_000)[-12000:]
    g = collections.OrderedDict()
    for c in h1:
        g.setdefault(c.ts - c.ts % 14400, []).append(c)
    c4 = [Candle(k, v[0].open, max(x.high for x in v), min(x.low for x in v), v[-1].close, sum(x.volume for x in v))
          for k, v in g.items() if len(v) == 4]
    sc = score_signal(c4, "LONG", "ETH", {}, None, None, {"funding_rate": 0.002})
    assert 0 <= sc["score"] <= 89   # 1H 未確認 → 最高 89
    tr = simulate("supertrend", c4, "4h", Settings(), market_key="ETH", btc_close={}, h1=h1)
    assert tr and all(t["score"] is not None for t in tr)
    assert any(t["confirm"] and t["confirm"].get("net_r") is not None for t in tr)
    # 4H 分數不含 1H 確認（不偷看未來）→ 最高 89；確認後的分數另存
    assert all(t["score"] <= 89 for t in tr)
    assert any(t["confirm"] and t["confirm"].get("score") is not None for t in tr)
    from app.backtest import score_compare
    rows = score_compare({("supertrend", "4h"): tr})
    st = [r for r in rows if r["strategy"] == "supertrend"][0]
    assert st["live_group"] == "1H 確認＋分數≥90" and "1H 確認＋分數≥85" in st["groups"]


def test_wb_gates_config():
    from app.strategies import WB_GATES
    assert WB_GATES == {"supertrend": 90, "model_f": 85}
