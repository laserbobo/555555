"""帳務稽核：用手算得出的小案例，證明評分、成本、驗證結論的算術正確。"""
from app.backtest import verdict_of
from app.config import CostModel
from app.grading import grade
from tests.helpers import TF, c

COSTS = CostModel(fee_rate=0.0005, slippage_rate=0.0002, funding_rate_8h=0.0001)


def test_full_exit_cost_by_hand():
    # 多單 100 進、止損 90（風險 10）、TP1 110，下一根碰到 TP1 全出。
    # 成本（價格單位）= 進場 100×0.07% + 出場 110×0.07% + 資金費率 100×0.01%×(4h/8h)
    #               = 0.07 + 0.077 + 0.005 = 0.152 → 0.0152 倍風險
    o = grade("LONG", 100, 90, 110, None, None, "full_at_tp1", 10, [c(0, 100, 111, 99, 108)], TF, COSTS)
    assert o.exit_reason == "TP" and abs(o.gross_r - 1.0) < 1e-12
    assert abs(o.cost_r - 0.0152) < 1e-12 and abs(o.net_r - 0.9848) < 1e-12


def test_half_then_target_cost_by_hand():
    # 第 1 根到 110 出一半（+1 倍風險×0.5），第 2 根到 130 出另一半（+3 倍風險×0.5）→ 未扣成本 2.0
    # 成本 = 100×0.07% + 0.5×110×0.07% + 0.5×130×0.07% + 100×0.01%×(8h/8h) = 0.164 → 0.0164
    bars = [c(0, 100, 111, 99, 109), c(TF, 109, 131, 108, 129)]
    o = grade("LONG", 100, 90, 110, None, 130, "half_tp1_be_tp3", 10, bars, TF, COSTS)
    assert o.exit_reason == "TP" and abs(o.gross_r - 2.0) < 1e-12
    assert abs(o.net_r - (2.0 - 0.0164)) < 1e-12


def test_half_then_breakeven_by_hand():
    # 出一半後回到進場價 → 另一半 0；未扣成本 0.5
    bars = [c(0, 100, 111, 99, 109), c(TF, 109, 109, 99.5, 100)]
    o = grade("LONG", 100, 90, 110, None, 130, "half_tp1_be_tp3", 10, bars, TF, COSTS)
    assert o.exit_reason == "BE" and abs(o.gross_r - 0.5) < 1e-12 and o.net_r < 0.5


def test_short_sign_by_hand():
    o = grade("SHORT", 100, 110, 90, None, None, "full_at_tp1", 10, [c(0, 100, 101, 89, 92)], TF,
              CostModel(0, 0, 0))
    assert abs(o.gross_r - 1.0) < 1e-12
    o2 = grade("SHORT", 100, 110, 90, None, None, "full_at_tp1", 10, [c(0, 100, 111, 99, 108)], TF,
               CostModel(0, 0, 0))
    assert abs(o2.gross_r + 1.0) < 1e-12


def test_same_bar_resolved_by_hourly_bars():
    big = c(0, 100, 111, 89, 100)  # 同一根 4H 同時碰到 90 與 110
    tp_first = {0: [c(0, 100, 111, 99, 108), c(3600, 108, 109, 89, 95)]}
    stop_first = {0: [c(0, 100, 101, 89, 95), c(3600, 95, 111, 94, 108)]}
    both = {0: [c(0, 100, 111, 89, 100)]}
    nc = CostModel(0, 0, 0)
    assert grade("LONG", 100, 90, 110, None, None, "full_at_tp1", 5, [big], TF, nc, sub_bars=tp_first).exit_reason == "TP"
    assert grade("LONG", 100, 90, 110, None, None, "full_at_tp1", 5, [big], TF, nc, sub_bars=stop_first).exit_reason == "STOP"
    o = grade("LONG", 100, 90, 110, None, None, "full_at_tp1", 5, [big], TF, nc, sub_bars=both)
    assert o.exit_reason == "STOP" and o.ambiguous
    assert grade("LONG", 100, 90, 110, None, None, "full_at_tp1", 5, [big], TF, nc).exit_reason == "STOP"


def _t(r):
    return {"net_r": r}


def test_verdict_never_passes_when_losing():
    win = [_t(1.0), _t(-0.5)] * 20
    assert verdict_of(win, win, 30) == "通過"
    # 樣本外平均為正但雜訊大（扣一個標準誤後 ≤ 0）→ 未通過
    noisy = [_t(3.0), _t(-2.9)] * 20
    assert verdict_of(win, noisy, 30) == "未通過"
    # 樣本內虧、樣本外賺 → 未通過
    assert verdict_of([_t(-1.0)] * 40, win, 30) == "未通過"
    # 全部虧 → 一定未通過
    lose = [_t(-0.2)] * 40
    assert verdict_of(lose, lose, 30) == "未通過"
    assert verdict_of(win, win[:10], 30) == "樣本不足"


def test_known_strategy_on_trending_series():
    """必勝的已知情境：價格每根漲 1，多單止損 −10、目標 +10，扣成本後每筆一定是 +1 減成本。"""
    bars = [c(i * TF, 100 + i, 101 + i, 99.5 + i, 101 + i) for i in range(1, 30)]
    o = grade("LONG", 100, 90, 110, None, None, "full_at_tp1", 60, bars, TF, COSTS)
    assert o.exit_reason == "TP" and 0.95 < o.net_r < 1.0


def test_retired_strategies_removed_everywhere():
    from app.strategies import BACKTEST_PLAN, EXPERIMENTAL, RETIRED, STRATEGIES, ACTIVE_NAMES
    assert RETIRED == {"vegas", "model_e", "model_a", "model_b", "model_c", "adx_stochrsi", "model_d"}
    assert not RETIRED & set(STRATEGIES) and not RETIRED & {k for k, _ in BACKTEST_PLAN} and not RETIRED & set(ACTIVE_NAMES)
    from app.strategies import LIVE_1H
    assert EXPERIMENTAL == {"chan", "chan_1h"}   # 纏論只回測、不上線
    assert set(STRATEGIES) == {"vegas_vol", "supertrend", "model_f", "macd_div"}
    assert not LIVE_1H


def test_verdict_detail_names_failed_criterion():
    from app.backtest import verdict_detail
    t = lambda r: {"net_r": r}  # noqa: E731
    ins = [t(0.5)] * 40
    noisy = [t(3.0), t(-1.0), t(-1.0), t(-0.9)] * 10   # 平均 +0.025，標準誤遠大於平均
    d = verdict_detail(ins, noisy, 30)
    assert d["verdict"] == "未通過" and d["failed"] == ["oos_se"]
    d = verdict_detail(ins, [t(1.0)] * 10, 30)
    assert d["verdict"] == "樣本不足" and "n_oos" in d["failed"]
    d = verdict_detail(ins, [t(1.0), t(0.8)] * 20, 30)
    assert d["verdict"] == "通過" and d["failed"] == []


def test_store_hides_retired_signals(tmp_path):
    from app.store import Store
    s = Store(str(tmp_path / "x.db"))
    s.hidden_strategies = {"model_a"}
    base = {"market": "BTC", "strategy_version": "v", "direction": "LONG", "tf": "4h", "source": "demo",
            "bar_ts": 1, "bar_close_ts": 2, "detected_at": 3, "mode": "live", "entry": 100, "stop": 90,
            "tp1": 110, "tp2": None, "tp3": None, "exit_plan": "full_at_tp1", "max_hold_bars": 5,
            "reasons": [], "params": {}, "costs": {}}
    for st in ("model_a", "vegas"):
        s.insert_signal({**base, "uid": st, "strategy": st})
    assert [x["strategy"] for x in s.signals()] == ["vegas"]


def test_walk_forward_verdict():
    from app.backtest import wf_detail
    day = 86400
    mk = lambda i, r: {"bar_close_ts": i * day, "net_r": r}  # noqa: E731
    # 5 段、每段 30 筆；前 4 段賺、最近一段虧 → 未通過（recent）
    tr = [mk(i, 0.5 if i % 2 else -0.2) for i in range(120)] + [mk(120 + i, -0.3) for i in range(30)]
    d = wf_detail(tr, 0, 150 * day, 100)
    assert d["verdict"] == "未通過" and "recent" in d["failed"] and len(d["segments"]) == 5
    # 穩定賺 → 通過
    tr = [mk(i, 1.0 if i % 3 else -0.8) for i in range(150)]
    assert wf_detail(tr, 0, 150 * day, 100)["verdict"] == "通過"
    # 筆數不足
    assert wf_detail(tr[:50], 0, 150 * day, 100)["verdict"] == "樣本不足"
    # 只有一段大賺、其他小虧 → 合計可能為正但段數不夠 → 未通過
    tr = [mk(i, -0.1) for i in range(120)] + [mk(120 + i, 5.0 if i % 2 else -1) for i in range(30)]
    d = wf_detail(tr, 0, 150 * day, 100)
    assert d["verdict"] == "未通過" and "segments" in d["failed"]


def test_no_trial_group_d_follows_normal_rule(tmp_path):
    import json as _j
    from types import SimpleNamespace
    from app.backtest import CODE_VERSION
    from app.config import Settings
    from app.engine import Engine
    from app.markets import MARKET_BY_KEY
    from app.store import Store
    from app.strategies import BACKTEST_PLAN
    st = Store(str(tmp_path / "x.db"))
    tot = {"model_f": 5.0, "vegas_vol": -3.0}
    rep = {"code_version": CODE_VERSION, "summary": [
        {"strategy": k, "tf": tf, "in_sample": {"closed": 40, "total_r": tot.get(k, -1.0)},
         "out_of_sample": {"closed": 0, "total_r": 0}} for k, tf in BACKTEST_PLAN]}
    st.set_meta("backtest_report", _j.dumps(rep))
    e = Engine(Settings(data_dir=str(tmp_path)), st, {})
    btc = MARKET_BY_KEY["BTC"]
    assert e._paper_rule(btc, "model_x", "A")[0] is False        # 名單外、未驗證 → 觀察
    assert e._paper_rule(btc, "model_f", "C") == (True, "符合規則，開模擬單")   # 不看等級
    assert e._paper_rule(btc, "model_f", "A", SimpleNamespace(entry=100.0, stop=116.0))[0] is False  # 止損 > 10%
    assert e._paper_rule(btc, "vegas_vol", "A")[0] is True       # 使用者指定的四個策略：未通過也開


def test_delete_signals_blocks_reinsert(tmp_path):
    from app.store import Store
    st = Store(str(tmp_path / "y.db"))
    row = {"uid": "radar:ENA:vegas_vol:v:SHORT:1", "market": "radar:ENA", "strategy": "vegas_vol", "strategy_version": "v",
           "direction": "SHORT", "tf": "4h", "source": "binance", "bar_ts": 1, "bar_close_ts": 1796760000, "detected_at": 1796760000,
           "mode": "live", "entry": 0.10615, "stop": 0.1233, "tp1": 0.089, "tp2": None, "tp3": None, "exit_plan": "half_tp1_trail",
           "max_hold_bars": 10, "reasons": [], "params": {}, "costs": {}}
    sid = st.insert_signal(row)
    from app.api import _one_time_cleanup
    _one_time_cleanup(st)
    assert st.signal(sid) is None and row["uid"] in st.deleted_uids()


def test_report_ok_requires_all_plan_strategies():
    from app.backtest import CODE_VERSION, report_ok
    from app.strategies import BACKTEST_PLAN
    full = {"code_version": CODE_VERSION, "summary": [{"strategy": k, "tf": tf} for k, tf in BACKTEST_PLAN]}
    assert report_ok(full)
    # 多出已移除的策略不影響
    assert report_ok({**full, "summary": full["summary"] + [{"strategy": "model_a", "tf": "4h"}]})
    # 少了目前名單上的策略 → 要重跑
    assert not report_ok({**full, "summary": full["summary"][1:]})
    assert not report_ok({**full, "code_version": "old"})


def test_engine_runs_4h_only_after_adx_removed(tmp_path):
    import asyncio
    from app.config import Settings
    from app.engine import Engine
    from app.sources.demo import DemoSource
    from app.store import Store
    st = Store(str(tmp_path / "x.db"))
    e = Engine(Settings(data_dir=str(tmp_path), sources=("demo",), demo_mode=True), st, {"demo": DemoSource()})
    asyncio.run(e.scan_all())
    tfs = {(s["strategy"], s["tf"]) for s in st.signals()}
    assert tfs and all(tf == "4h" for k, tf in tfs)


def test_full_at_tp2_exit():
    bars = [c(i * TF, 100 + i, 101 + i, 99.5 + i, 101 + i) for i in range(1, 40)]
    o = grade("LONG", 100, 90, 115, 125, None, "full_at_tp2", 1000, bars, TF, COSTS)
    assert o.exit_reason == "TP" and o.tp1_hit and 2.4 < o.net_r < 2.5


def test_chan_no_lookahead_and_backtest_only():
    """纏論：只用到當下為止的 K 線 → 截掉後面的資料，前面已觸發的訊號完全一樣；而且不在即時策略裡。"""
    from app.chan import detect_chan
    from app.sources.demo import synthetic_series
    from app.strategies import STRATEGIES
    cs = synthetic_series("ETH", "4h", 1_780_000_000)[-2500:]
    full = detect_chan(cs)
    cut = 1800
    part = detect_chan(cs[:cut])
    key = lambda s: (s.direction, s.bar_index, round(s.entry, 8), round(s.stop, 8), round(s.tp2, 8))
    early = [key(s) for s in full if s.bar_index < cut - 40]
    assert early and set(early) <= {key(s) for s in part}
    assert "chan" not in STRATEGIES and "chan_1h" not in STRATEGIES
    for s in full:
        sg = 1 if s.direction == "LONG" else -1
        assert (s.entry - s.stop) * sg > 0 and (s.tp1 - s.entry) * sg > 0 and (s.tp2 - s.tp1) * sg > 0
