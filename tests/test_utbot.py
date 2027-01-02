"""UT Bot 快慢線（v0.4.175）：只在 NEAR、ETH、AAVE 開。"""
import asyncio
import random
from dataclasses import replace

import pytest

from app.indicators import Candle
from app.markets import MARKET_BY_KEY, CORE
from app.strategies import UTBOT_MARKETS, detect_utbot, off_strategies
from tests.test_trader import FakeEx, M, mk, sig

run = asyncio.run


def walk(n=900, seed=3):
    rnd, p, out = random.Random(seed), 100.0, []
    for i in range(n):
        o, p = p, p * (1 + rnd.gauss(0, 0.012))
        out.append(Candle(i * 14400, o, max(o, p) * 1.003, min(o, p) * 0.997, p, 1.0))
    return out


def test_detector_levels_and_no_lookahead():
    b = walk()
    sigs = detect_utbot(b)
    assert len(sigs) > 10 and {s.direction for s in sigs} == {"LONG", "SHORT"}
    for s in sigs:
        g = 1 if s.direction == "LONG" else -1
        assert (s.entry - s.stop) * g > 0 and abs((s.tp1 - s.entry) * g / abs(s.entry - s.stop) - 1.1) < 1e-9
        assert s.exit_plan == "full_at_tp1" and s.max_hold_bars == 30
    for s in sigs[-5:]:
        cut = detect_utbot(b[: s.bar_index + 1])[-1]
        assert (cut.bar_index, cut.direction, cut.stop) == (s.bar_index, s.direction, s.stop)


def test_only_three_core_coins():
    assert UTBOT_MARKETS == {"NEAR", "ETH", "AAVE"}
    on = {m.key for m in CORE if "utbot" not in off_strategies(m.kind, m.key)}
    assert on == UTBOT_MARKETS
    assert "macd_div" not in off_strategies("core", "NEAR") and "macd_div" not in off_strategies("core", "LTC")
    assert all("utbot" in off_strategies(k, "NEAR") for k in ("radar", "watch", "retired"))


@pytest.mark.parametrize("coin", ["BTC", "SOL", "XRP", "AVAX", "LTC", "LINK"])
def test_other_coins_never_order_even_if_env_says_so(coin):
    ex = FakeEx()
    t, _, _ = mk(ex)
    t.s = replace(t.s, trade_core_strategies=("macd_div", "utbot"))
    assert run(t.execute(sig(market=coin, strategy="utbot"), MARKET_BY_KEY[coin])) is None and t.rows() == [] and ex.calls == []


@pytest.mark.parametrize("coin", sorted(UTBOT_MARKETS))
def test_orders_with_core_rules_and_one_position_per_coin(coin):
    ex = FakeEx()
    t, _, _ = mk(ex)          # 主機 .env 只寫 macd_div 也要下
    m = replace(MARKET_BY_KEY[coin], symbols={"binance": "BTCUSDT"})
    assert t.s.trade_core_strategies == ("macd_div",)
    run(t.execute(sig(id=1, market=coin, strategy="utbot"), m))
    r = t.rows()[0]
    assert r["status"] == "OPEN" and {"sl", "tp1"} <= set(r["orders"])
    assert abs(r["qty"] * 100 - t.s.trade_margin_u * t.s.trade_leverage) < 1
    run(t.execute(sig(id=2, market=coin, strategy="macd_div"), m))
    assert t.rows()[0]["status"] == "SKIPPED" and "已經有實單" in t.rows()[0]["reason"]


def test_same_filters_as_core():
    ex = FakeEx()
    t, _, _ = mk(ex)
    m = replace(MARKET_BY_KEY["NEAR"], symbols={"binance": "BTCUSDT"})
    bad = sig(market="NEAR", strategy="utbot")
    bad["params"] = {**bad["params"], "mtf": {**(bad["params"].get("mtf") or {}), "n": 1, "of": 4}}
    run(t.execute(bad, m))
    assert t.rows()[0]["status"] == "SKIPPED" and "共振" in t.rows()[0]["reason"]
