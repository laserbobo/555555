import asyncio

import pytest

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
    assert {"ETH", "NEAR", "AAVE", "AVAX", "LTC", "LINK"} == {s["market"] for s in sigs}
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


def test_hype_has_no_signals_and_cannot_come_back_via_radar_or_watchlist(tmp_path):
    """JIM 2026-12-31「訊號拔掉他」：HYPE 不出新訊號，雷達與自選都加不回來；已開的單追蹤到出場。"""
    import dataclasses
    import json
    from app import markets as mk
    assert "HYPE" not in {m.key for m in mk.CORE} and mk.RETIRED_BY_KEY["HYPE"].kind == "retired"
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    try:
        assert mk.set_watchlist(["HYPE", "PEPE"], 30) == ["PEPE"]
        # 主機資料庫裡若已有 HYPE 的雷達名單，重啟還原時也不會加回
        store.set_meta("radar_markets", json.dumps({"HYPE": NOW, "WIF": NOW}))
        eng.restore_radar_markets()
        assert "HYPE" not in mk.MARKET_BY_KEY and "WIF" in mk.MARKET_BY_KEY
        eng._update_radar_markets({"coins": [{"coin": "HYPE", "symbol": "HYPEUSDT"}]}, NOW)
        assert "HYPE" not in mk.MARKET_BY_KEY
    finally:
        mk.set_radar_markets([])
        mk.set_watchlist([], 30)

    # 移除前的紀錄，加上一筆還沒出場的即時單（用已出場的那筆改成進行中）
    asyncio.run(eng.scan_market(dataclasses.replace(mk.RETIRED_BY_KEY["HYPE"], kind="core")))
    old = next(s for s in store.signals(market="HYPE") if s["status"] == "CLOSED")
    row = {k: v for k, v in old.items() if k != "id"}
    row.update(uid="HYPE:open", mode="live", status="OPEN", exit_ts=None, exit_reason=None)
    oid = store.insert_signal(row)
    before = {s["id"] for s in store.signals(market="HYPE", include_hidden=True)}
    asyncio.run(eng.scan_all())
    assert {s["id"] for s in store.signals(market="HYPE", include_hidden=True)} == before
    done = store.signal(oid)
    assert done["status"] == "CLOSED" and done["exit_reason"] == old["exit_reason"]


@pytest.mark.parametrize("coin", ["BTC", "SOL", "XRP"])
def test_board_only_coins_no_new_signals(tmp_path, coin, monkeypatch):
    """JIM 2026-12-31：BTC、SOL、XRP 看板留著，但不發訊號、不開模擬單；已開的單追蹤到出場，舊紀錄保留；其他幣照常。"""
    from app import engine as em, markets as mk
    from app.markets import MARKET_BY_KEY
    assert mk.SIGNAL_OFF == {"BTC", "SOL", "XRP"} and MARKET_BY_KEY[coin].kind == "core"
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    # 停發前的紀錄
    monkeypatch.setattr(em, "SIGNAL_OFF", frozenset())
    asyncio.run(eng.scan_market(MARKET_BY_KEY[coin]))
    old = next(s for s in store.signals(market=coin) if s["status"] == "CLOSED")
    row = {k: v for k, v in old.items() if k != "id"}
    row.update(uid=f"{coin}:open", mode="live", status="OPEN", exit_ts=None, exit_reason=None)
    oid = store.insert_signal(row)
    row.update(uid=f"{coin}:pend", params={"wb_gate": 90, "wb_pending": True, "paper_if_pass": True})
    pid = store.insert_signal(row)
    before = {s["id"] for s in store.signals(market=coin, include_hidden=True)}
    # 刪掉一筆已結束的：沒停發的話，重掃會把它補回來
    gone = next(s["id"] for s in store.signals(market=coin) if s["mode"] == "backtest")
    store.conn.execute("DELETE FROM signals WHERE id=?", (gone,))
    monkeypatch.setattr(em, "SIGNAL_OFF", mk.SIGNAL_OFF)
    asyncio.run(eng.scan_all())
    assert {s["id"] for s in store.signals(market=coin, include_hidden=True)} == before - {gone}
    assert store.signal(oid)["status"] == "CLOSED" and store.signal(oid)["exit_reason"] == old["exit_reason"]
    p = store.signal(pid)["params"]
    assert p["wb_pending"] is False and p["wb_pass"] is False and not p.get("paper")
    st = store.market_status()[coin]
    assert st["ticker"]["price"] and st["panel"]["doors"][3]["text"] == "只看盤，不發訊號"
    assert store.signals(market="ETH")


def test_radar_has_no_macd_signals_but_tracks_open_ones(tmp_path):
    """JIM 2026-12-22：雷達小幣不做 MACD 柱背離；主幣照做；已經開的雷達 MACD 單追蹤到出場。"""
    from dataclasses import replace
    from app.markets import MARKET_BY_KEY
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    core = MARKET_BY_KEY["ETH"]
    asyncio.run(eng.scan_market(core))
    macd = store.signals(market="ETH", strategy="macd_div")
    assert macd, "主幣的 MACD 柱背離不受影響"
    others = {s["strategy"] for s in store.signals(market="ETH")} - {"macd_div"}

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
    assert others and {s["strategy"] for s in store.signals(market="RDR", include_hidden=True)} == {"macd_div"}   # 2026-12-31 雷達策略全停


def test_radar_open_f_and_supertrend_tracked_but_pending_confirm_dropped(tmp_path):
    """JIM 2026-12-31「都停掉吧」：停用前開的 F、超級趨勢追蹤到出場；還在等 1H 確認的不再發出。"""
    from dataclasses import replace
    from app.markets import MARKET_BY_KEY
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    core = MARKET_BY_KEY["ETH"]
    asyncio.run(eng.scan_market(core))
    closed = [s for s in store.signals(market="ETH", include_hidden=True) if s["status"] != "OPEN" and s["strategy"] in ("supertrend", "model_f")]
    assert closed
    old = closed[0]
    row = {k: v for k, v in old.items() if k != "id"}
    row.update(uid="RDR:old", market="RDR", mode="live", status="OPEN", exit_ts=None, exit_reason=None)
    old_id = store.insert_signal(row)
    row.update(uid="RDR:pend", strategy="supertrend", bar_close_ts=NOW - 2 * 3600,
               params={**(old["params"] or {}), "wb_gate": 90, "wb_pending": True, "wb_pass": False, "paper_if_pass": True, "paper": False})
    pend_id = store.insert_signal(row)
    asyncio.run(eng.scan_market(replace(core, key="RDR", kind="radar")))
    done = store.signal(old_id)
    assert (done["status"], done["exit_reason"], done["net_r"]) == (old["status"], old["exit_reason"], old["net_r"])
    p = store.signal(pend_id)["params"]
    assert not p["wb_pending"] and not p["wb_pass"] and not p["paper"]
    assert {s["id"] for s in store.signals(market="RDR", include_hidden=True)} == {old_id, pend_id}


def test_core_and_radar_have_no_vegas_vol_and_open_ones_are_tracked(tmp_path):
    """JIM 2026-12-26 主幣、2026-12-31 雷達小幣不做 Vegas＋量能；自選幣照做；停用前開的單追蹤到出場。"""
    from dataclasses import replace
    from app.markets import MARKET_BY_KEY
    eng, store = make(tmp_path, {"demo": DemoSource(lambda: NOW)}, ("demo",))
    core = MARKET_BY_KEY["ETH"]
    asyncio.run(eng.scan_market(replace(core, key="WCH", kind="watch")))
    old = next(s for s in store.signals(market="WCH", strategy="vegas_vol") if s["status"] != "OPEN")
    for m in (core, replace(core, key="RDR", kind="radar")):
        row = {k: v for k, v in old.items() if k != "id"}
        row.update(uid=f"{m.key}:old", market=m.key, mode="live", status="OPEN", exit_ts=None, exit_reason=None)
        old_id = store.insert_signal(row)
        asyncio.run(eng.scan_market(m))
        assert [s["id"] for s in store.signals(market=m.key, strategy="vegas_vol", include_hidden=True)] == [old_id]
        done = store.signal(old_id)
        assert (done["status"], done["exit_reason"], done["net_r"]) == (old["status"], old["exit_reason"], old["net_r"])
    assert store.signals(market="ETH", strategy="supertrend") or store.signals(market="ETH", strategy="model_f")


def test_disabled_strategy_records_hidden_from_page_and_stats(tmp_path):
    """JIM 2026-12-26：主幣 Vegas＋量能、雷達 MACD 的舊紀錄不顯示、不計入；進行中的保留；資料庫不刪。"""
    from app.markets import set_radar_markets
    import time
    from fastapi.testclient import TestClient
    from app.api import create_app
    s = Settings(data_dir=str(tmp_path), demo_mode=True, sources=("demo",))
    app = create_app(s, start_scheduler=False)
    store, now = Store(s.db_path), int(time.time())

    def add(market, strategy, status="CLOSED", radar=False, mode="live"):
        i = store.insert_signal({
            "uid": f"{market}:{strategy}:{status}:{mode}", "market": market, "strategy": strategy, "strategy_version": "v",
            "direction": "LONG", "tf": "4h", "source": "demo", "bar_ts": now - 14400, "bar_close_ts": now,
            "detected_at": now + 5, "mode": mode, "entry": 100.0, "stop": 95.0, "tp1": 105.0, "tp2": None, "tp3": None,
            "exit_plan": "half_tp1_trail", "max_hold_bars": 180, "reasons": [],
            "params": {"paper": True, "radar_paper": radar}, "costs": {}})
        if status == "CLOSED":
            store.update_outcome(i, {"status": "CLOSED", "exit_ts": now, "exit_reason": "TP", "gross_r": 1.0, "net_r": 1.0, "cost_r": 0.0})
        return i
    hidden = {add("BTC", "vegas_vol"), add("BTC", "vegas_vol", mode="backtest"), add("ZEC", "vegas_vol"),
              add("PEPE", "macd_div", radar=True)}
    op = add("ETH", "vegas_vol", "OPEN")
    shown = {op, add("BTC", "macd_div")}
    # JIM 2026-12-31「網頁只留主幣」：雷達小幣不論策略、進行中或已結束，都不顯示、不計入
    alts = {add("PEPE", "vegas_vol", radar=True), add("PEPE", "macd_div", "OPEN", radar=True), add("WIF", "model_f", "OPEN", radar=True)}
    store.insert_flow("radar:PEPE", {"kind": "oi", "direction": "LONG", "label": "x", "chased": False, "reasons": [], "price": 1.0}, {}, now, 0)
    set_radar_markets(["PEPE"])
    with TestClient(app) as c:
        d = c.get("/api/summary").json()
        assert {x["id"] for x in d["recent"]} == shown
        assert d["summary"]["closed"] == 1 and d["by_strategy"]["vegas_vol"]["closed"] == 0
        assert d["radar_paper"] is None and d["summary"]["open"] == 1
        ov = c.get("/api/overview").json()
        assert not ov["show_alts"] and "PEPE" not in {m["key"] for m in ov["markets"]} and {"BTC", "ETH", "XAU", "CL"} <= {m["key"] for m in ov["markets"]}
        assert "小幣雷達" not in c.get("/api/health").text
        assert not [f for f in c.get("/api/flows").json()["flows"] if f["market"].startswith("radar:")]
        assert not [x for x in c.get("/api/feed").json()["items"] if x["type"] == "flow"]
        op_ = c.get("/api/open").json()
        assert not alts & ({x["id"] for x in op_["positions"]} | {int(k) for k in op_["floats"]})
        assert {x["id"] for x in c.get("/api/feed").json()["items"] if x["type"] == "signal"} == shown
        assert op in {x["id"] for x in c.get("/api/open").json()["positions"]}
        assert [r["strategy"] for r in c.get("/api/scorecard").json()["rows"]] == ["macd_div", "all"]
    set_radar_markets([])
    assert hidden | alts <= {x["id"] for x in store.signals(include_hidden=True)}
