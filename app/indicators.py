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
