import asyncio

from app.config import Settings
from app.engine import Engine
from app.sources.base import SourceError
from app.sources.demo import DemoSource
from app.store import Store

NOW = 1_796_000_000


class Blocked:
    name = "binance"

    async def fetch_klines(self, *a):
        raise SourceError("HTTP 451", status=451, blocked=True)

    async def fetch_ticker(self, *a):
        raise SourceError("HTTP 451", status=451, blocked=True)


class Renamed(DemoSource):
    name = "okx"


def make(tmp_path, sources, order):
    s = Settings(data_dir=str(tmp_path), sources=order)
    store = Store(s.db_path)
    return Engine(s, store, sources, now_fn=lambda: NOW), store


def test_failover_when_primary_blocked(tmp_path):
    eng, store = make(tmp_path, {"binance": Blocked(), "okx": Renamed(lambda: NOW)},
                      ("binance", "okx"))
    from app.markets import MARKET_BY_KEY
    m = MARKET_BY_KEY["BTC"]
    m2 = type(m)(m.key, m.name, m.group, {**m.symbols, "okx": "BTC"})
    st = asyncio.run(eng.scan_market(m2))
    assert st["source"] == "okx"
    assert any("451" in e for e in st["errors"])
    assert st["state"] in ("OK", "WARMUP")


def test_first_run_is_backtest_and_published_fields_are_locked(tmp_path):
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    asyncio.run(eng.scan_all())
    sigs = store.signals()
    assert sigs, "示範資料應產生回測訊號"
    assert {s["mode"] for s in sigs} == {"backtest"}
    # 同一市場同一策略不重疊
    for key in {(s["market"], s["strategy"]) for s in sigs}:
        rows = sorted([s for s in sigs if (s["market"], s["strategy"]) == key],
                      key=lambda s: s["bar_close_ts"])
        for a, b in zip(rows, rows[1:]):
            assert a["exit_ts"] is not None and a["exit_ts"] <= b["bar_close_ts"]
    before = {s["uid"]: (s["entry"], s["stop"], s["tp1"]) for s in sigs}
    asyncio.run(eng.scan_all())  # 再跑一次不會重複或改動
    after = store.signals()
    assert len(after) == len(sigs)
    assert {s["uid"]: (s["entry"], s["stop"], s["tp1"]) for s in after} == before


def test_store_update_cannot_touch_locked_fields(tmp_path):
    store = Store(str(tmp_path / "x.db"))
    row = {"uid": "u", "market": "BTC", "strategy": "vegas", "strategy_version": "v",
           "direction": "LONG", "tf": "4h", "source": "demo", "bar_ts": 1, "bar_close_ts": 2,
           "detected_at": 3, "mode": "live", "entry": 100, "stop": 90, "tp1": 110, "tp2": None,
           "tp3": None, "exit_plan": "full_at_tp1", "max_hold_bars": 5, "reasons": [],
           "params": {}, "costs": {}}
    sid = store.insert_signal(row)
    store.update_outcome(sid, {"status": "CLOSED", "entry": 1, "net_r": 1.0})
    s = store.signal(sid)
    assert s["entry"] == 100 and s["status"] == "CLOSED" and s["net_r"] == 1.0
    assert store.insert_signal(row) is None  # 同一 uid 不重複


def test_chart_only_markets_get_quote_but_no_signals(tmp_path):
    """使用者 2026-12-13：黃金、原油只留報價列與圖表；XRP、NEAR、AAVE 是完整市場。"""
    from app.backtest import backtest_markets
    from app.markets import CHART_ONLY, MARKET_BY_KEY
    assert CHART_ONLY == {"XAU", "CL"}
    for k in ("XRP", "NEAR", "AAVE", "AVAX", "LTC", "LINK"):
        assert MARKET_BY_KEY[k].kind == "core" and MARKET_BY_KEY[k].group == "crypto"
        assert MARKET_BY_KEY[k].symbols["binance"] == k + "USDT"
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    asyncio.run(eng.scan_all())
    sigs = store.signals()
    assert not [s for s in sigs if s["market"] in CHART_ONLY]
    assert {"XRP", "NEAR", "AAVE", "AVAX", "LTC", "LINK"} <= {s["market"] for s in sigs}
    st = store.market_status()
    assert st["XAU"]["ticker"]["price"] and "panel" not in st["XAU"]
    assert [m.key for m in backtest_markets(Settings(backtest_markets=()))
            if m.key in CHART_ONLY] == []


def test_retired_market_tracks_open_trades_only(tmp_path):
    """使用者 2026-12-20：ZEC 移出主幣；舊單追蹤到出場，不再產生新訊號，也不在頁籤／回測／下單名單。"""
    import dataclasses
    from app.backtest import backtest_markets
    from app.markets import CORE, MARKET_BY_KEY, RETIRED_BY_KEY
    assert "ZEC" not in MARKET_BY_KEY and "ZEC" in RETIRED_BY_KEY
    assert "ZEC" not in {m.key for m in CORE}
    assert {"AVAX", "LTC", "LINK"} <= {m.key for m in CORE if m.kind == "core"}
    assert "ZEC" not in {m.key for m in backtest_markets(Settings(backtest_markets=()))}
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    asyncio.run(eng.scan_market(dataclasses.replace(RETIRED_BY_KEY["ZEC"], kind="core")))   # 移除前的紀錄
    before = {s["id"] for s in store.signals(market="ZEC")}
    assert before
    asyncio.run(eng.scan_all())
    after = {s["id"] for s in store.signals(market="ZEC")}
    assert after == before


def test_radar_has_no_macd_signals_but_tracks_open_ones(tmp_path):
    """JIM 2026-12-22：雷達小幣不做 MACD 柱背離；主幣照做；已經開的雷達 MACD 單追蹤到出場。"""
    from dataclasses import replace
    from app.markets import MARKET_BY_KEY
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    core = MARKET_BY_KEY["BTC"]
    asyncio.run(eng.scan_market(core))
    macd = store.signals(market="BTC", strategy="macd_div")
    assert macd, "主幣的 MACD 柱背離不受影響"
    others = {s["strategy"] for s in store.signals(market="BTC")} - {"macd_div"}

    radar = replace(core, key="RDR", kind="radar")
    # 停用前就開的單：用主幣已出場的那筆改成雷達幣的進行中單
    old = next(s for s in macd if s["status"] != "OPEN")
    row = {k: v for k, v in old.items() if k != "id"}
    row.update(uid="RDR:old", market="RDR", mode="live", status="OPEN", exit_ts=None, exit_reason=None)
    old_id = store.insert_signal(row)
    asyncio.run(eng.scan_market(radar))
    assert [s["id"] for s in store.signals(market="RDR", strategy="macd_div")] == [old_id]
    done = store.signal(old_id)
    assert (done["status"], done["exit_reason"], done["net_r"]) == (old["status"], old["exit_reason"], old["net_r"])
    assert {s["strategy"] for s in store.signals(market="RDR")} - {"macd_div"} == others
