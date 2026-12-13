"""技術指標（自行實作，純函式）。輸入為已收盤 K 線序列。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Candle:
    ts: int        # 開盤時間（UTC 秒）
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy: float | None = None   # 主動買入量（幣安 K 線才有；R013 I-042 用）


def ema(values: list[float], period: int) -> list[float | None]:
    """指數移動平均；前 period-1 根為 None，第 period 根以 SMA 起算。"""
    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    k = 2.0 / (period + 1)
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def true_range(candles: list[Candle]) -> list[float]:
    tr: list[float] = []
    for i, c in enumerate(candles):
        if i == 0:
            tr.append(c.high - c.low)
        else:
            pc = candles[i - 1].close
            tr.append(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc)))
    return tr


def atr(candles: list[Candle], period: int = 14) -> list[float | None]:
    """Wilder ATR。"""
    tr = true_range(candles)
    out: list[float | None] = [None] * len(candles)
    if len(candles) < period:
        return out
    prev = sum(tr[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(candles)):
        prev = (prev * (period - 1) + tr[i]) / period
        out[i] = prev
    return out


def macd_hist(closes: list[float], fast: int = 12, slow: int = 26,
              signal: int = 9) -> list[float | None]:
    ef, es = ema(closes, fast), ema(closes, slow)
    line: list[float | None] = [
        (a - b) if a is not None and b is not None else None for a, b in zip(ef, es)]
    first = next((i for i, v in enumerate(line) if v is not None), None)
    out: list[float | None] = [None] * len(closes)
    if first is None:
        return out
    sig = ema([v for v in line[first:]], signal)  # type: ignore[misc]
    for j, s in enumerate(sig):
        i = first + j
        if s is not None and line[i] is not None:
            out[i] = line[i] - s  # type: ignore[operator]
    return out


def rsi(values: list[float], period: int = 14) -> list[float | None]:
    """Wilder RSI。"""
    out: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return out
    gains = losses = 0.0
    for i in range(1, period + 1):
        d = values[i] - values[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / period, losses / period
    out[period] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(period + 1, len(values)):
        d = values[i] - values[i - 1]
        ag = (ag * (period - 1) + max(d, 0)) / period
        al = (al * (period - 1) + max(-d, 0)) / period
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def sma(values: list[float | None], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    for i in range(period - 1, len(values)):
        w = values[i - period + 1: i + 1]
        if all(v is not None for v in w):
            out[i] = sum(w) / period  # type: ignore[arg-type]
    return out


def stoch_rsi(closes: list[float], rsi_len: int = 14, stoch_len: int = 14,
              k: int = 3, d: int = 3) -> tuple[list[float | None], list[float | None]]:
    """隨機 RSI（%K、%D，0–100）。"""
    r = rsi(closes, rsi_len)
    raw: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        w = r[max(0, i - stoch_len + 1): i + 1]
        if i - stoch_len + 1 < 0 or any(v is None for v in w):
            continue
        lo, hi = min(w), max(w)  # type: ignore[type-var]
        raw[i] = 50.0 if hi == lo else (r[i] - lo) / (hi - lo) * 100  # type: ignore[operator]
    kk = sma(raw, k)
    return kk, sma(kk, d)


def adx(candles: list[Candle], period: int = 14) -> list[float | None]:
    """Wilder ADX（標準算法）。"""
    n = len(candles)
    out: list[float | None] = [None] * n
    if n < 2 * period + 1:
        return out
    tr = true_range(candles)
    pdm, ndm = [0.0] * n, [0.0] * n
    for i in range(1, n):
        up = candles[i].high - candles[i - 1].high
        dn = candles[i - 1].low - candles[i].low
        pdm[i] = up if up > dn and up > 0 else 0.0
        ndm[i] = dn if dn > up and dn > 0 else 0.0
    atr_s = sum(tr[1:period + 1])
    p_s, n_s = sum(pdm[1:period + 1]), sum(ndm[1:period + 1])
    dx: list[float] = []
    for i in range(period, n):
        if i > period:
            atr_s = atr_s - atr_s / period + tr[i]
            p_s = p_s - p_s / period + pdm[i]
            n_s = n_s - n_s / period + ndm[i]
        pdi = 100 * p_s / atr_s if atr_s else 0.0
        ndi = 100 * n_s / atr_s if atr_s else 0.0
        dx.append(0.0 if pdi + ndi == 0 else 100 * abs(pdi - ndi) / (pdi + ndi))
        j = len(dx)
        if j == period:
            out[i] = sum(dx) / period
        elif j > period:
            out[i] = (out[i - 1] * (period - 1) + dx[-1]) / period  # type: ignore[operator]
    return out


def supertrend(candles: list[Candle], period: int = 10,
               mult: float = 2.5) -> tuple[list[float | None], list[int]]:
    """超級趨勢線與方向（+1 多、−1 空、0 無資料）。"""
    a = atr(candles, period)
    n = len(candles)
    line: list[float | None] = [None] * n
    direction = [0] * n
    fu = fl = None
    for i, c in enumerate(candles):
        if a[i] is None:
            continue
        mid = (c.high + c.low) / 2
        bu, bl = mid + mult * a[i], mid - mult * a[i]  # type: ignore[operator]
        if fu is None:
            fu, fl, direction[i] = bu, bl, 1
        else:
            pc = candles[i - 1].close
            fu = bu if bu < fu or pc > fu else fu
            fl = bl if bl > fl or pc < fl else fl
            prev = direction[i - 1] or 1
            if prev == 1 and c.close < fl:
                direction[i] = -1
            elif prev == -1 and c.close > fu:
                direction[i] = 1
            else:
                direction[i] = prev
        line[i] = fl if direction[i] == 1 else fu
    return line, direction


def choppiness(candles: list[Candle], period: int = 14) -> list[float | None]:
    """震盪指數 CHOP（>61.8 視為震盪、<38.2 視為趨勢）。"""
    import math
    tr = true_range(candles)
    out: list[float | None] = [None] * len(candles)
    for i in range(period, len(candles)):
        w = candles[i - period + 1: i + 1]
        hi, lo = max(c.high for c in w), min(c.low for c in w)
        s = sum(tr[i - period + 1: i + 1])
        if hi > lo and s > 0:
            out[i] = 100 * math.log10(s / (hi - lo)) / math.log10(period)
    return out
