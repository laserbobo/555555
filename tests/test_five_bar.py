"""五柱共振調整版：v0.4.176 在 LINK、ETH 開，v0.4.177 停用（不再有新訊號與新單，未平倉的照舊管理到出場）。"""
import asyncio
import random
from dataclasses import replace

import pytest

import app.strategies as st
from app.config import Settings
from app.engine import Engine
from app.indicators import Candle
from app.markets import CORE, MARKET_BY_KEY
from app.store import Store
from app.strategies import FIVE_BAR_MARKETS, STOPPED_STRATEGIES, detect_five_bar, five_bar_state, hidden_record, off_strategies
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


def test_off_everywhere():
    assert not FIVE_BAR_MARKETS and "five_bar" in STOPPED_STRATEGIES
    assert all("five_bar" in off_strategies(m.kind, m.key) for m in CORE)
    assert all("five_bar" in off_strategies(k, "ETH") for k in ("radar", "watch", "retired"))
    assert "utbot" in off_strategies("core", "LINK") and "utbot" not in off_strategies("core", "ETH")
    assert "macd_div" not in off_strategies("core", "LINK") | off_strategies("core", "ETH")


@pytest.mark.parametrize("coin", ["LINK", "ETH", "AVAX", "LTC", "NEAR", "AAVE", "BTC"])
def test_no_coin_orders_even_if_env_lists_it(coin):
    ex = FakeEx()
    t, _, _ = mk(ex)
    t.s = replace(t.s, trade_core_strategies=("macd_div", "five_bar"))
    assert run(t.execute(sig(market=coin, strategy="five_bar"), MARKET_BY_KEY[coin])) is None and t.rows() == [] and ex.calls == []


class Src:
    name = "binance"

    def __init__(self, data, now):
        self.data, self.now, self.calls = data, now, []

    async def fetch_klines(self, symbol, tf, limit):
        self.calls.append(tf)
        b = {"15m": self.data[0], "4h": self.data[1], "1d": self.data[2]}[tf]
        return [c for c in b if c.ts <= self.now[0]][-limit:]

    async def fetch_ticker(self, symbol):
        return {"price": 1.0, "change_24h_pct": 0.0, "funding_rate": None, "open_interest_usd": None}


def test_stopped_but_open_trade_runs_to_exit(tmp_path, data, hits, monkeypatch):
    """停用前開的單：停用後不出新訊號、不抓 15 分 K 線，但照原本的止損止盈與 3 天期限追蹤到出場，出場後隱藏。"""
    t, s = hits[0]
    now = [t - 14400 + 60]
    src = Src(data, now)
    settings = Settings(data_dir=str(tmp_path), sources=("binance",))
    store, sent = Store(settings.db_path), []
    store.hidden_record = hidden_record
    eng = Engine(settings, store, {"binance": src}, executor=lambda x, c: sent.append(x), now_fn=lambda: now[0])
    link = MARKET_BY_KEY["LINK"]
    monkeypatch.setattr("app.engine.FIVE_BAR_MARKETS", {"LINK"})
    monkeypatch.setitem(st.COIN_STRATEGIES, "five_bar", {"LINK"})
    monkeypatch.setattr(st, "CORE_OFF_STRATEGIES", st.CORE_OFF_STRATEGIES - {"five_bar"})
    run(eng.scan_market(link))
    now[0] = t + 60
    run(eng.scan_market(link))                     # 停用前：開出一筆
    got = store.signals(strategy="five_bar", status="OPEN")
    assert len(got) == 1 and got[0]["direction"] == s.direction
    monkeypatch.undo()                             # 更新到停用的版本
    src.calls.clear()
    sent.clear()
    now[0] = t + 120
    run(eng.scan_market(link))
    assert [x["id"] for x in store.signals(strategy="five_bar")] == [got[0]["id"]]   # 還沒出場：照常顯示
    for k in range(1, 20):
        now[0] = t + k * 14400 + 60
        run(eng.scan_market(link))
    done = store.signals(strategy="five_bar", include_hidden=True)
    assert len(done) == 1 and done[0]["status"] != "OPEN" and done[0]["stop"] == got[0]["stop"] and done[0]["tp1"] == got[0]["tp1"]
    assert store.signals(strategy="five_bar") == []
    assert "15m" not in src.calls and not [x for x in sent if x["strategy"] == "five_bar"]
