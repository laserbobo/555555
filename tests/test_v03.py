"""v0.3.0 新模組：指標、規則出場、資金異動、四道門、回測驗證、小幣雷達、自選清單。"""
import asyncio
import math

from app import radar
from app.backtest import evaluate, run_all
from app.config import CostModel, Settings
from app.flows import detect_events, quadrant
from app.grading import grade
from app.indicators import adx, choppiness, stoch_rsi, supertrend
from app.markets import CORE, MARKETS, MARKET_BY_KEY, set_watchlist
from app.sources.demo import synthetic_series
from app.state import market_state
from app.store import Store
from tests.helpers import TF, bars, c

NOCOST = CostModel(0, 0, 0)


# ---------------------------------------------------------------- indicators
def test_adx_high_in_steady_trend():
    up = bars([100 + i for i in range(80)], spread=0.2)
    assert adx(up)[-1] > 50


def test_supertrend_flips_on_reversal():
    prices = [100 + i for i in range(40)] + [140 - 3 * i for i in range(30)]
    _, d = supertrend(bars(prices, spread=0.5))
    assert d[39] == 1 and d[-1] == -1


def test_choppiness_range_vs_trend():
    rng = bars([100 + (1 if i % 2 else -1) for i in range(60)], spread=0.5)
    trend = bars([100 + 2 * i for i in range(60)], spread=0.5)
    assert choppiness(rng)[-1] > 61.8 > choppiness(trend)[-1]


def test_stoch_rsi_bounds():
    k, d = stoch_rsi([100 + 5 * math.sin(i / 3) for i in range(120)])
    vals = [v for v in k + d if v is not None]
    assert vals and all(0 <= v <= 100 for v in vals)


# ---------------------------------------------------------------- grading
def test_rule_exit_at_close():
    after = [c(0, 100, 102, 99, 101), c(TF, 101, 103, 100, 102)]
    o = grade("LONG", 100.0, 90.0, 130.0, None, None, "full_at_tp1", 30, after, TF, NOCOST,
              exit_flags=[False, True])
    assert o.exit_reason == "RULE" and abs(o.gross_r - 0.2) < 1e-9 and o.bars_held == 2


def test_half_tp1_trail_keeps_runner_until_rule():
    after = [c(0, 100, 111, 99, 108), c(TF, 108, 125, 107, 120)]
    o = grade("LONG", 100.0, 90.0, 110.0, None, None, "half_tp1_trail", 30, after, TF, NOCOST,
              exit_flags=[False, True])
    assert o.tp1_hit and o.exit_reason == "RULE"
    assert abs(o.gross_r - (0.5 * 1.0 + 0.5 * 2.0)) < 1e-9


# ---------------------------------------------------------------- flows
def test_quadrant_labels():
    assert quadrant(0.02, 0.1) == "新多單進場"
    assert quadrant(-0.02, 0.1) == "新空單進場"
    assert quadrant(0.02, -0.1) == "空單回補"
    assert quadrant(-0.02, -0.1) == "多單平倉"


def test_detect_events_thresholds_and_chase_guard():
    assert detect_events("crypto", {"oi_3h": 0.02}, 100.0, 1.0) == []
    ev = detect_events("crypto", {"oi_3h": 0.06}, 100.0, 12.0)
    assert len(ev) == 1 and ev[0]["chased"] and ev[0]["label"].startswith("已大幅移動")
    # 小幣門檻較寬：6% 不觸發
    assert detect_events("alt", {"oi_3h": 0.06}, 100.0, 1.0) == []
    f = detect_events("crypto", {"funding_3d": 0.002}, 100.0, 0.0)
    assert f[0]["kind"] == "funding" and "多方擁擠" in f[0]["label"]


# ---------------------------------------------------------------- state
def test_market_state_shape():
    cs = synthetic_series("BTC", "4h", 1_780_000_000)[-800:]
    st = market_state(cs, [], TF)
    assert st["status"] in ("可交易機會", "機會靠近", "有分歧", "位置不佳", "等待進場位", "無明確方向")
    assert st["headline"]
    assert [d["name"][:3] for d in st["doors"]] == ["門 1", "門 2", "門 3", "門 4"]
    assert {"adx", "chop", "daily_bias"} <= set(st["quality"])


def test_market_state_short_history():
    assert market_state(bars([100.0] * 50), [], TF)["status"] == "資料不足"


# ---------------------------------------------------------------- backtest
def _t(ts, r):
    return {"bar_close_ts": ts, "status": "CLOSED", "exit_ts": ts + 1, "net_r": r, "gross_r": r,
            "tp1_hit": r > 0, "best_tp": 1 if r > 0 else 0, "ambiguous": False, "exit_reason": "TP"}


def test_evaluate_verdicts():
    good = [_t(i, 0.5) for i in range(40)]
    assert evaluate(good, 20)["verdict"] == "通過"
    bad_oos = [_t(i, 0.5 if i < 20 else -0.5) for i in range(40)]
    assert evaluate(bad_oos, 20)["verdict"] == "未通過"
    assert evaluate(good, 35)["verdict"] == "樣本不足"


def test_run_all_demo_report_structure():
    now = 1_780_000_000
    hist = {(m.key, tf): ("demo", synthetic_series(m.key, tf, now))
            for m in CORE[:1] for tf in ("1h", "4h", "1d")}
    rep = run_all(hist, Settings(demo_mode=True))
    assert rep["summary"] and all(s["verdict"] in ("通過", "未通過", "樣本不足") for s in rep["summary"])
    assert any(r["market"] == "BTC" and "in_sample" in r for r in rep["rows"])
    # TP1 出場比例對照：每個策略各比例同一批交易，筆數相同
    for r in rep["tp1_compare"]:
        ns = {v["n"] for v in r["groups"].values()}
        assert len(ns) == 1 and ns.pop() > 0
        assert sum("現行" in k for k in r["groups"]) == 1
    # 最長持有對照：30 根「一次一筆」＝主回測的 MACD；「全部各自算」各長度筆數相同
    hc = {r["strategy"]: r for r in rep["hold_compare"]}
    if "macd_div" in hc:
        m = hc["macd_div"]
        main = [s for s in rep["summary"] if s["strategy"] == "macd_div" and s["tf"] == "4h"][0]
        n_main = main["in_sample"]["closed"] + main["out_of_sample"]["closed"]
        assert [v["hold"] for v in m["modes"]["one"]] == [30, 60, 90]
        assert m["modes"]["one"][0]["n"] == n_main
        assert len({v["n"] for v in m["modes"]["all"]}) <= 2


# ---------------------------------------------------------------- watchlist
def test_watchlist_adds_and_resets():
    try:
        added = set_watchlist(["pepe", "BTC", "bad-1", "WIF", "PEPE"], limit=5)
        assert added == ["PEPE", "WIF"]
        assert MARKET_BY_KEY["PEPE"].symbols["okx"] == "PEPE-USDT-SWAP"
        assert len(MARKETS) == len(CORE) + 2
        assert set_watchlist(["A1", "B2", "C3"], limit=2) == ["A1", "B2"]
    finally:
        set_watchlist([], 0)
    assert len(MARKETS) == len(CORE) and "PEPE" not in MARKET_BY_KEY


# ---------------------------------------------------------------- radar
NOW = 1_780_000_000
INFO = {"symbols": [
    {"symbol": "AAAUSDT", "baseAsset": "AAA", "quoteAsset": "USDT", "contractType": "PERPETUAL",
     "status": "TRADING", "underlyingType": "COIN", "onboardDate": (NOW - 90 * 86400) * 1000},
    {"symbol": "NEWUSDT", "baseAsset": "NEW", "quoteAsset": "USDT", "contractType": "PERPETUAL",
     "status": "TRADING", "underlyingType": "COIN", "onboardDate": (NOW - 5 * 86400) * 1000},
    {"symbol": "XAUUSDT", "baseAsset": "XAU", "quoteAsset": "USDT", "contractType": "PERPETUAL",
     "status": "TRADING", "underlyingType": "COMMODITY", "onboardDate": 0},
    {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "contractType": "PERPETUAL",
     "status": "TRADING", "underlyingType": "COIN", "onboardDate": 0},
    {"symbol": "THINUSDT", "baseAsset": "THIN", "quoteAsset": "USDT", "contractType": "PERPETUAL",
     "status": "TRADING", "underlyingType": "COIN", "onboardDate": 0},
]}
TICKERS = [{"symbol": s, "quoteVolume": v, "lastPrice": "1.0", "priceChangePercent": ch}
           for s, v, ch in (("AAAUSDT", "5e7", "20"), ("NEWUSDT", "9e7", "1"), ("XAUUSDT", "9e8", "0"),
                            ("BTCUSDT", "9e9", "0"), ("THINUSDT", "1e6", "50"))]


def test_radar_eligible_filters_junk():
    rows = radar.eligible(INFO, TICKERS, {"BTC"}, NOW, min_age_days=30, min_turnover=2e7)
    assert [r["coin"] for r in rows] == ["AAA"]
    assert radar.light_flags(rows[0]) == ["24h 大漲"]


def test_radar_rank_and_chase_label():
    rows = [{"coin": "A", "change_24h_pct": 20.0, "turnover_usd": 1e8, "oi_24h": 0.4},
            {"coin": "B", "change_24h_pct": 1.0, "turnover_usd": 5e8, "oi_24h": 0.05},
            {"coin": "C", "change_24h_pct": 1.0, "turnover_usd": 9e8}]
    out = radar.rank(rows, 2)
    assert [r["coin"] for r in out] == ["A", "B"]
    assert out[0]["chased"] and out[0]["quadrant"] == "新多單進場" and not out[1]["chased"]


def test_engine_scan_radar_records_events_and_outcomes(tmp_path):
    from app.engine import Engine
    store = Store(str(tmp_path / "t.db"))
    clock = {"t": NOW}
    eng = Engine(Settings(), store, {}, now_fn=lambda: clock["t"])
    snap = radar.demo_scan(Settings(), now=NOW)

    async def fn():
        return dict(snap, prices={"DEMOC": 0.0071})
    asyncio.run(eng.scan_radar(fn))
    evs = [e for e in store.flows() if e["market"].startswith(radar.PREFIX)]
    assert evs and all(e["price"] for e in evs)
    clock["t"] = NOW + 25 * 3600

    async def later():
        return dict(snap, prices={"DEMOC": 0.0080, "DEMOA": 0.40, "DEMOB": 1.9})
    asyncio.run(eng.scan_radar(later))
    e = min((x for x in store.flows() if x["market"] == "radar:DEMOC"), key=lambda x: x["ts"])
    assert e["done"] == 1 and e["price_24h"] == 0.0080 and e["max_up_pct"] > 12
    assert store.get_meta("radar")


def test_radar_coins_become_tracked_markets_and_feed(tmp_path):
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.engine import Engine
    from app.markets import set_radar_markets
    store = Store(str(tmp_path / "t.db"))
    eng = Engine(Settings(), store, {}, now_fn=lambda: NOW)
    try:
        async def fn():
            return radar.demo_scan(Settings(), now=NOW)
        asyncio.run(eng.scan_radar(fn))
        tracked = [m.key for m in MARKETS if m.kind == "radar"]
        assert set(tracked) == {"DEMOA", "DEMOB", "DEMOC"}
        assert MARKET_BY_KEY["DEMOA"].symbols == {"binance": "DEMOAUSDT", "demo": "DEMOA"}
        set_watchlist(["WIF"], 5)  # 自選清單重設時不會把雷達幣弄丟
        assert "DEMOA" in MARKET_BY_KEY and "WIF" in MARKET_BY_KEY
        app = create_app(Settings(data_dir=str(tmp_path), demo_mode=True, sources=("demo",)),
                         start_scheduler=False)
        with TestClient(app) as cl:
            d = cl.get("/api/feed").json()
            assert d["channels"]["web"] == "開" and d["channels"]["telegram_on"] is False
    finally:
        set_radar_markets([])
        set_watchlist([], 0)


def test_headline_never_claims_opportunity_without_all_gates():
    cs = synthetic_series("BTC", "4h", 1_780_000_000)[-800:]
    base = market_state(cs, [], TF)
    if base["direction"] is None:
        return
    sig = [{"bar_ts": cs[-1].ts, "direction": base["direction"], "strategy": "vegas"}]
    st = market_state(cs, sig, TF)
    door3 = st["doors"][2]["ok"]
    if door3:
        assert st["status"] == "可交易機會"
    else:
        assert st["status"] == "位置不佳" and "可交易機會" not in st["headline"]


def test_location_check():
    from app.state import location_check
    cs = synthetic_series("ETH", "4h", 1_780_000_000)[-400:]
    c = cs[-1].close
    from app.indicators import atr
    a = atr(cs, 14)[-1]
    # 突破型：站在突破位置外側 1 ATR 內才算到位；太遠＝追價；沒站上＝不算
    assert location_check(cs, "LONG", "model_f", c - 0.5 * a)[0] is True
    ok, text = location_check(cs, "LONG", "model_f", c - 2 * a)
    assert ok is False and "追價" in text
    assert location_check(cs, "LONG", "model_f", c + 0.1 * a)[0] is False
    assert location_check(cs, "SHORT", "model_d", c + 0.5 * a)[0] is True
    ok2, text2 = location_check(cs, "LONG", "vegas")
    assert isinstance(ok2, bool) and text2


def test_levels_always_have_support_and_resistance_at_new_high():
    from app.state import nearest_levels
    cs = bars([100 + i * 0.5 for i in range(400)], spread=0.3)  # 一路創新高，上方沒有歷史區間
    lv = nearest_levels(cs, 1.0)
    assert lv["resistance"] is not None and lv["support"] is not None
    assert lv["resistance"]["sources"]
    assert lv["resistance"]["dist_atr"] >= 0


def test_door3_text_cases():
    cs = synthetic_series("SOL", "4h", 1_780_000_000)[-900:]
    t = market_state(cs, [], TF)["doors"][2]["text"]
    assert "無可用區間" not in t
    assert ("ATR" in t) or ("資料不足" in t)


def test_deploy_info_reads_status_file(tmp_path, monkeypatch):
    import json as _j
    from app.api import _deploy_info
    from app.config import Settings
    s = Settings(data_dir=str(tmp_path))
    monkeypatch.setenv("GIT_COMMIT", "")
    assert _deploy_info(s).get("auto") is None
    (tmp_path / "deploy-status.json").write_text(_j.dumps({
        "branch": "main", "commit": "abc1234", "updated_at": 5,
        "last_rollback": {"time": 9, "note": "x", "to": "def5678"}, "events": [{"kind": "updated"}]}))
    d = _deploy_info(s)
    assert d["auto"] and d["commit"] == "abc1234" and d["branch"] == "main" and d["last_rollback"]["to"] == "def5678"


def test_support_broken_through_is_not_support():
    from app.state import nearest_levels
    # 先在 100 附近盤整形成區間，然後跌破到 95：100 那個區應該變成壓力，不是「到位的支撐」
    seq = [100 + (i % 6 - 3) * 0.3 for i in range(300)] + [100 - i * 0.05 for i in range(100)]
    cs = bars(seq, spread=0.3)
    lv = nearest_levels(cs, 1.0)
    price = cs[-1].close
    assert lv["support"] is None or lv["support"]["low"] <= price
    assert lv["resistance"] is not None and lv["resistance"]["high"] >= price


def test_round_level_scales_with_price():
    from app.state import _round_level
    assert _round_level(23298, True) == 24000 and _round_level(23298, False) == 23000
    assert _round_level(27.2, True) == 28 and _round_level(0.00715, False) == 0.0071


def test_tp1_compare_all_strategies():
    from app.backtest import tp1_compare, BACKTEST_PLAN
    fk = next(k for k in BACKTEST_PLAN if k[0] == "model_f")
    mk = next(k for k in BACKTEST_PLAN if k[0] == "macd_div")
    v = lambda a, b, c, d: {"0": a, "50": b, "70": c, "100": d}
    f_ts = [{"has_tp2": True, "tp1_hit": True, "net_r": 1.6, "tp1_var": v(2.5, 2.0, 1.6, 1.0), "risk_pct": 5.0, "bar_close_ts": 0},
            {"has_tp2": False, "tp1_hit": False, "net_r": -1.0, "tp1_var": v(-1, -1, -1, -1), "risk_pct": 5.0, "bar_close_ts": 86400}]
    m_ts = [{"has_tp2": False, "tp1_hit": True, "net_r": 1.0, "tp1_var": v(0.0, 0.5, 0.7, 1.0), "risk_pct": 5.0, "bar_close_ts": 0}]
    rows = {r["strategy"]: r for r in tp1_compare({fk: f_ts, mk: m_ts})}
    gf, gm = rows["model_f"]["groups"], rows["macd_div"]["groups"]
    assert rows["model_f"]["n_tp2"] == 1 and len(gf) == 5 and len(gm) == 4
    assert gm["TP1 全部出場（現行）"]["total"] > gm["TP1 出 50%"]["total"]
    assert gf["TP1 不出（只移保本，全部等出場訊號）"]["total"] > gf["TP1 全部出場"]["total"]


def test_grade_tp1_fraction_variants():
    from app.grading import grade
    from tests.test_audit import COSTS
    from tests.helpers import TF, c
    bars = [c(0, 100, 105, 95, 103), c(TF, 103, 111, 101, 110), c(2 * TF, 110, 120, 105, 118), c(3 * TF, 118, 119, 99, 100)]
    full = grade("LONG", 100, 90, 110, None, None, "half_tp1_trail", 10, bars, TF, COSTS, tp1_frac=1.0)
    none = grade("LONG", 100, 90, 110, None, None, "half_tp1_trail", 10, bars, TF, COSTS, tp1_frac=0.0)
    # 反轉旗標只在 TP1 之後生效：第 1 根的旗標不理，第 3 根收盤出場（118）
    flags = [True, False, True, False]
    rev = grade("LONG", 100, 90, 110, None, None, "half_tp1_trail", 10, bars, TF, COSTS, tp1_frac=0.5,
                exit_flags=flags, flags_after_tp1=True)
    assert full.exit_reason == "TP" and abs(full.gross_r - 1.0) < 1e-9
    assert none.exit_reason == "BE" and abs(none.gross_r) < 1e-9
    assert rev.exit_reason == "RULE" and abs(rev.gross_r - (0.5 * 1.0 + 0.5 * 1.8)) < 1e-9