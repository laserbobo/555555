"""五柱共振調整版（v0.4.176）：只在 LINK、ETH 開。"""
import asyncio
import random
from dataclasses import replace

import pytest

import app.strategies as st
from app.config import Settings
from app.engine import LATE_GRACE_SEC, Engine
from app.indicators import Candle
from app.markets import CORE, MARKET_BY_KEY
from app.sources.base import SourceError
from app.store import Store
from app.strategies import FIVE_BAR_MARKETS, detect_five_bar, five_bar_state, off_strategies
from tests.test_trader import FakeEx, mk, sig

run = asyncio.run
DAY = 86400
T0 = 20_000 * DAY


def agg(bars, sec):
    out = {}
    for c in bars:
        out.setdefault(c.ts // sec * sec, []).append(c)
    return [Candle(k, v[0].open, max(c.high for c in v), min(c.low for c in v), v[-1].close, sum(c.volume for c in v))
            for k, v in out.items() if len(v) * 900 == sec]


@pytest.fixture(scope="module")
def data():
    """300 天隨機走勢；每個 4H 收盤算一次，找出成立的時間。"""
    rnd, p, m15 = random.Random(5), 100.0, []
    drift = 0.0
    for i in range(300 * 96):
        if i % 60 == 0:
            drift = rnd.gauss(0, 0.0006)
        o, p = p, p * (1 + drift + rnd.gauss(0, 0.0012))
        m15.append(Candle(T0 + i * 900, o, max(o, p) * 1.0004, min(o, p) * 0.9996, p, rnd.random() + (i // 300) % 3))
    return m15, agg(m15, 14400), agg(m15, DAY)


def at(data, t):
    m15, c4, d1 = data
    k = (t - T0) // 900
    return [c for c in c4 if c.ts + 14400 <= t], m15[max(0, k - 1499):k + 1], [c for c in d1 if c.ts <= t]


@pytest.fixture(scope="module")
def hits(data):
    out = []
    for t in range(T0 + 260 * DAY, T0 + 299 * DAY, 14400):
        for s in detect_five_bar(*at(data, t)):
            out.append((t, s))
    return out


def test_levels_and_rule(data, hits):
    assert len(hits) >= 3
    for t, s in hits:
        g = 1 if s.direction == "LONG" else -1
        c4, m15, d1 = at(data, t)
        assert s.bar_ts + 14400 == t and s.entry == c4[-1].close and s.bar_index == len(c4) - 1
        assert (s.entry - s.stop) * g > 0 and abs((s.tp1 - s.entry) * g / abs(s.entry - s.stop) - 1.5) < 1e-9
        assert s.exit_plan == "full_at_tp1" and s.max_hold_bars == 18
        assert five_bar_state(c4, m15, d1, t) == g and five_bar_state(c4, m15, d1, t - 14400) != g


def test_later_bars_do_not_change_state(data, hits):
    """多給之後的 K 線（含還沒收完的日線）結果不變：沒有偷看未來。"""
    m15, c4, d1 = data
    for t, s in hits:
        k = (t - T0) // 900
        g = 1 if s.direction == "LONG" else -1
        assert five_bar_state(c4, m15[k - 1499:k + 50], d1, t) == g


def test_missing_or_stale_data_gives_nothing(data, hits):
    t, _ = hits[0]
    c4, m15, d1 = at(data, t)
    assert detect_five_bar(c4) == []
    small = [c for c in m15 if c.ts + 900 <= t]
    assert five_bar_state(c4, small[:-1], d1, t) is None            # 最新一根還沒進來
    assert five_bar_state(c4, small[:700] + small[701:], d1, t) is None   # 中間缺一根
    assert five_bar_state(c4, small, d1[-100:], t) is None          # 日線不夠
    quiet = [replace(c, volume=(0.1 if c.ts >= t - DAY else 1.0)) for c in m15]
    assert detect_five_bar(c4, quiet, d1) == []                       # 沒放量


def test_only_link_and_eth():
    assert FIVE_BAR_MARKETS == {"LINK", "ETH"}
    assert {m.key for m in CORE if "five_bar" not in off_strategies(m.kind, m.key)} == FIVE_BAR_MARKETS
    assert all("five_bar" in off_strategies(k, "ETH") for k in ("radar", "watch", "retired"))
    assert "utbot" in off_strategies("core", "LINK") and "utbot" not in off_strategies("core", "ETH")


@pytest.mark.parametrize("coin", ["BTC", "SOL", "XRP", "AVAX", "LTC", "NEAR", "AAVE"])
def test_other_coins_never_order(coin):
    ex = FakeEx()
    t, _, _ = mk(ex)
    t.s = replace(t.s, trade_core_strategies=("macd_div", "five_bar"))
    assert run(t.execute(sig(market=coin, strategy="five_bar"), MARKET_BY_KEY[coin])) is None and t.rows() == [] and ex.calls == []


@pytest.mark.parametrize("coin", sorted(FIVE_BAR_MARKETS))
def test_orders_with_core_rules_and_one_position_per_coin(coin):
    ex = FakeEx()
    t, _, _ = mk(ex)
    m = replace(MARKET_BY_KEY[coin], symbols={"binance": "BTCUSDT"})
    run(t.execute(sig(id=1, market=coin, strategy="five_bar"), m))
    r = t.rows()[0]
    assert r["status"] == "OPEN" and {"sl", "tp1"} <= set(r["orders"])
    run(t.execute(sig(id=2, market=coin, strategy="macd_div"), m))
    assert t.rows()[0]["status"] == "SKIPPED" and "已經有實單" in t.rows()[0]["reason"]


def test_core_filters_still_apply():
    ex = FakeEx()
    t, _, _ = mk(ex)
    bad = sig(market="LINK", strategy="five_bar")
    bad["params"] = {**bad["params"], "mtf": {**(bad["params"].get("mtf") or {}), "n": 1, "of": 4}}
    run(t.execute(bad, replace(MARKET_BY_KEY["LINK"], symbols={"binance": "BTCUSDT"})))
    assert t.rows()[0]["status"] == "SKIPPED" and "共振" in t.rows()[0]["reason"]


class Src:
    name = "binance"

    def __init__(self, data, now):
        self.data, self.now, self.fail, self.calls = data, now, False, []

    async def fetch_klines(self, symbol, tf, limit):
        self.calls.append(tf)
        if tf == "15m" and self.fail:
            raise SourceError("timeout")
        b = {"15m": self.data[0], "4h": self.data[1], "1d": self.data[2]}[tf]
        return [c for c in b if c.ts <= self.now[0]][-limit:]

    async def fetch_ticker(self, symbol):
        return {"price": 1.0, "change_24h_pct": 0.0, "funding_rate": None, "open_interest_usd": None}


def test_engine_live_signal_once_with_retry(tmp_path, data, hits, monkeypatch):
    t, s = hits[-1]
    now = [t - 14400 + 60]
    src = Src(data, now)
    settings = Settings(data_dir=str(tmp_path), sources=("binance",))
    store, sent = Store(settings.db_path), []
    eng = Engine(settings, store, {"binance": src}, executor=lambda x, c: sent.append(x), now_fn=lambda: now[0])
    link, avax = MARKET_BY_KEY["LINK"], MARKET_BY_KEY["AVAX"]
    run(eng.scan_market(link))                     # 第一次掃描建立起點
    store.conn.execute("DELETE FROM signals")
    eng._five_done.clear()
    sent.clear()
    now[0], src.fail = t + 15, True
    run(eng.scan_market(link))                     # 15 分 K 線抓不到：不出訊號、也不影響掃描
    assert not store.signals(strategy="five_bar", include_hidden=True)
    src.fail = False
    now[0] = t + 300
    run(eng.scan_market(link))                     # 下一輪補上，仍算即時
    got = store.signals(strategy="five_bar", include_hidden=True)
    assert len(got) == 1 and got[0]["mode"] == "live" and got[0]["direction"] == s.direction and abs(got[0]["stop"] - s.stop) < 1e-9
    assert got[0]["params"]["paper"] and [x["strategy"] for x in sent if x["strategy"] == "five_bar"] == ["five_bar"]
    src.calls.clear()
    run(eng.scan_market(link))                     # 同一根不重抓、不重複發
    assert "15m" not in src.calls and len(store.signals(strategy="five_bar", include_hidden=True)) == 1
    run(eng.scan_market(avax))
    assert "15m" not in src.calls
    now[0] = t + LATE_GRACE_SEC + 60
    eng._five_done.clear()
    run(eng.scan_market(link))
    assert "15m" not in src.calls
