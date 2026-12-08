from app.indicators import Candle

TF = 14400


def bars(prices, start=1_700_000_000, spread=0.0):
    """由收盤價序列產生 K 線：open=前一根收盤，high/low 包住 open/close。"""
    out, prev = [], prices[0]
    for i, p in enumerate(prices):
        o = prev
        out.append(Candle(start + i * TF, o, max(o, p) + spread, min(o, p) - spread, p, 1.0))
        prev = p
    return out


def c(ts, o, h, low, cl):
    return Candle(ts, o, h, low, cl, 1.0)
