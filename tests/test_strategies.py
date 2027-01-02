import math

from app.indicators import Candle
from app.strategies import atr_tier_stop, detect_macd_divergence, detect_vegas
from tests.helpers import TF, bars


def test_atr_tier_stop():
    c = Candle(0, 100, 100.5, 100, 100.2, 1)   # 長度 0.5 < 1 ATR
    assert atr_tier_stop(c, 1.0, "LONG")[0] == 99.0
    c = Candle(0, 100, 101.5, 100, 101, 1)     # 長度 1.5 → 2 ATR
    assert atr_tier_stop(c, 1.0, "LONG")[0] == 98.0
    assert atr_tier_stop(c, 1.0, "SHORT")[0] == 103.5
    c = Candle(0, 100, 103, 100, 102, 1)       # 長度 3 > 2 ATR → 不進場
    assert atr_tier_stop(c, 1.0, "LONG")[0] is None


def test_vegas_long_pullback_signal():
    from app.indicators import ema
    # 長期上漲形成多頭排列（單純上漲、從未回踩隧道時不應有訊號）
    prices = [100 * (1.003 ** i) for i in range(900)]
    assert detect_vegas(bars(prices, spread=0.5)) == []
    # 之後緩跌到接近隧道上緣，再出現一根下探隧道、收盤站回的 K 線
    p = prices[-1]
    while True:
        closes = prices + [p * 0.9985]
        t_hi = max(ema(closes, 144)[-1], ema(closes, 169)[-1])
        if p * 0.9985 < t_hi * 1.002:
            break
        p *= 0.9985
        prices.append(p)
    b = bars(prices, spread=0.5)
    last = b[-1]
    t_hi = max(ema(prices, 144)[-1], ema(prices, 169)[-1])
    from app.indicators import atr
    a = atr(b + [last], 14)[-1]
    low = t_hi - 0.2 * a
    b.append(Candle(last.ts + TF, last.close, last.close + 0.1, low, last.close, 1))
    sigs = detect_vegas(b)
    assert sigs, "回踩隧道應產生訊號"
    closes = [x.close for x in b]
    e144, e169 = ema(closes, 144), ema(closes, 169)
    for s in sigs:
        i = s.bar_index
        t_hi = max(e144[i], e169[i])
        assert s.direction == "LONG"
        assert b[i].low <= t_hi < b[i].close          # 回踩隧道且收盤站回
        assert s.stop < s.entry
        assert abs((s.tp1 - s.entry) - (s.entry - s.stop)) < 1e-6
        assert abs((s.tp3 - s.entry) - 3 * (s.entry - s.stop)) < 1e-6
    assert len(sigs) <= 2                              # 同段趨勢最多 2 次


def _wave(n, depth, period):
    return [-depth * math.sin(math.pi * i / period) for i in range(n)]


def test_macd_divergence_detects_bullish_and_uses_only_past_bars():
    # 價格三段下跌、每段跌勢減緩 → 產生底背離
    prices = [100.0] * 60
    p = 100.0
    for leg, (drop, n) in enumerate(((8, 12), (5, 12), (3, 12))):
        for i in range(n):
            p -= drop / n
            prices.append(p)
        for i in range(10):
            p += 2.0 / 10
            prices.append(p)
    for i in range(10):
        p += 0.4
        prices.append(p)
    b = bars(prices, spread=0.2)
    sigs = detect_macd_divergence(b)
    longs = [s for s in sigs if s.direction == "LONG"]
    assert longs, "應偵測到底背離"
    s = longs[0]
    assert s.params["divergence_count"] >= 2
    assert s.exit_plan == "full_at_tp1"
    assert abs((s.tp1 - s.entry) - 1.1 * (s.entry - s.stop)) < 1e-9
    # 無前視：截斷到訊號 K 線為止，同一訊號仍會出現
    cut = detect_macd_divergence(b[: s.bar_index + 1])
    assert any(x.bar_ts == s.bar_ts and x.direction == "LONG" for x in cut)


def test_no_signal_on_flat_market():
    b = bars([100.0] * 900, spread=0.1)
    assert detect_vegas(b) == [] and detect_macd_divergence(b) == []
