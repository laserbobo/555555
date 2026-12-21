"""v0.4.126：現價碰到出場價位就立刻重掃該市場。"""
import asyncio

from app.engine import Engine
from app.markets import MARKETS


def sig(**kw):
    base = {"direction": "SHORT", "entry": 0.06795, "stop": 0.07161, "tp1": 0.06429,
            "tp2": None, "tp3": None, "tp1_hit": 0, "mode": "live", "status": "OPEN"}
    return {**base, **kw}


def test_level_touched_short():
    t = Engine.level_touched
    assert not t(sig(), 0.06458)          # 還沒到 TP1
    assert t(sig(), 0.06429)              # 碰到 TP1
    assert t(sig(), 0.0717)               # 打到止損
    assert not t(sig(tp1_hit=1), 0.0642)  # TP1 已碰、沒有 TP2 → 只看保本與止損
    assert t(sig(tp1_hit=1), 0.068)       # 回到進場價（保本）


def test_level_touched_long():
    s = {"direction": "LONG", "entry": 100, "stop": 95, "tp1": 105, "tp2": 110, "tp3": None, "tp1_hit": 1}
    assert Engine.level_touched(s, 110.5)
    assert not Engine.level_touched(s, 107)


class FakeStore:
    def __init__(self, rows):
        self.rows = rows

    def signals(self, status=None, **_):
        return [r for r in self.rows if status is None or r["status"] == status]


def test_watch_exits_rescans_once_per_cooldown():
    m = next(x for x in MARKETS if "binance" in x.symbols and x.kind != "chart")
    eng = Engine.__new__(Engine)
    eng.store = FakeStore([sig(market=m.key), sig(market=m.key, id=2)])
    eng.scan_lock = asyncio.Lock()
    eng._exit_rescan_at = {}
    calls = []

    async def fake_scan(mk):
        calls.append(mk.key)
    eng.scan_market = fake_scan
    sym = m.symbols["binance"]
    assert asyncio.run(eng.watch_exits({sym: 0.06458})) == []
    assert asyncio.run(eng.watch_exits({sym: 0.0642})) == [m.key]
    assert asyncio.run(eng.watch_exits({sym: 0.0642})) == []   # 冷卻中不重複掃
    assert calls == [m.key]


def test_orphan_open_signal_coin_is_scanned_again():
    """FARTCOIN（2026-12-21）：進行中單的幣掉出雷達名單後要自動加回掃描。"""
    import json
    from app.markets import MARKET_BY_KEY, set_radar_markets

    class St:
        meta = {}
        def signals(self, status=None, **_):
            return [{"market": "FARTCOIN", "mode": "live", "status": "OPEN"},
                    {"market": "OLDBT", "mode": "backtest", "status": "OPEN"}]
        def get_meta(self, k):
            return self.meta.get(k)
        def set_meta(self, k, v):
            self.meta[k] = v
    eng = Engine.__new__(Engine)
    eng.store = St()
    eng.now_fn = lambda: 1000
    try:
        assert eng._adopt_orphans() == ["FARTCOIN"]
        assert "FARTCOIN" in MARKET_BY_KEY and "OLDBT" not in MARKET_BY_KEY
        assert MARKET_BY_KEY["FARTCOIN"].symbols["binance"] == "FARTCOINUSDT"
        assert "FARTCOIN" in json.loads(eng.store.meta["radar_markets"])
        assert eng._adopt_orphans() == []
    finally:
        set_radar_markets([])


def test_radar_open_trades_do_not_use_slots():
    """JIM 2026-12-21：上限 15 維持，有即時進行中單的幣不佔名額；回測補的歷史單、沒過門檻的單不算進行中。"""
    import json
    from types import SimpleNamespace
    from app.markets import MARKET_BY_KEY, set_radar_markets

    rows = [{"market": f"H{i}", "mode": "live", "status": "OPEN", "params": {"paper": True}} for i in range(12)]
    rows += [{"market": "BT", "mode": "backtest", "status": "OPEN", "params": {}},
             {"market": "GATED", "mode": "live", "status": "OPEN",
              "params": {"wb_gate": 90, "wb_pending": False, "wb_pass": False}},
             {"market": "BTC", "mode": "live", "status": "OPEN", "params": {}}]

    class St:
        def __init__(self):
            self.meta = {"radar_markets": json.dumps({f"H{i}": 100 for i in range(12)} | {"BT": 100, "GATED": 100})}
        def signals(self, status=None, **_):
            return rows
        def get_meta(self, k):
            return self.meta.get(k)
        def set_meta(self, k, v):
            self.meta[k] = v
    eng = Engine.__new__(Engine)
    eng.store = St()
    eng.s = SimpleNamespace(radar_deep=10, radar_keep_hours=72, radar_signal_max=15)
    coins = [{"coin": f"N{i}", "symbol": f"N{i}USDT"} for i in range(10)]
    try:
        eng._update_radar_markets({"coins": coins}, 1000)
        keep = json.loads(eng.store.meta["radar_markets"])
        assert all(f"H{i}" in keep for i in range(12))          # 進行中單的幣都留著
        assert all(f"N{i}" in keep for i in range(10))          # 前 10 名熱門幣全部掃到
        assert "BTC" not in keep                                 # 固定標的不進雷達名單
        assert len([k for k in keep if not k.startswith("H")]) <= 15
        eng.s.radar_signal_max = 10
        eng._update_radar_markets({"coins": coins}, 2000)
        keep = json.loads(eng.store.meta["radar_markets"])
        assert "BT" not in keep and "GATED" not in keep         # 只有回測／沒過門檻的單 → 照一般名額排隊
        assert all(f"N{i}" in keep for i in range(10)) and "N0" in MARKET_BY_KEY
    finally:
        set_radar_markets([])
