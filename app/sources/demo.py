"""示範資料來源：可重現的合成行情，只在 DEMO_MODE=1 時使用，網頁會明確標示「示範資料」。"""
from __future__ import annotations

import math
import random
import time
from typing import Any

from app.indicators import Candle
from app.sources.base import TF_SECONDS

START_PRICE = {"BTC": 60000.0, "ETH": 2500.0, "SOL": 120.0, "XAU": 3000.0, "CL": 70.0, "XRP": 2.0, "NEAR": 3.0, "AAVE": 250.0, "AVAX": 30.0, "LTC": 90.0, "LINK": 15.0, "HYPE": 30.0, "ZEC": 60.0}
EPOCH = 1704067200  # 2024-01-01 UTC


def synthetic_series(symbol: str, tf: str, end_ts: int) -> list[Candle]:
    step = TF_SECONDS[tf]
    rng = random.Random(f"{symbol}-{tf}")
    price = START_PRICE.get(symbol, 100.0)
    vol = 0.02 if symbol in ("HYPE", "ZEC") else 0.012 if symbol in ("BTC", "ETH", "SOL", "XRP", "NEAR", "AAVE", "AVAX", "LTC", "LINK") else 0.006
    out: list[Candle] = []
    drift = 0.0
    ts = EPOCH
    i = 0
    while ts + step <= end_ts + step:
        if i % 180 == 0:
            drift = rng.choice([-1, 1]) * rng.uniform(0.0004, 0.0018)
        cycle = 0.002 * math.sin(i / 23.0)
        ret = drift + cycle * 0.3 + rng.gauss(0, vol)
        o = price
        c = max(o * (1 + ret), 0.01)
        h = max(o, c) * (1 + abs(rng.gauss(0, vol / 2)))
        low = min(o, c) * (1 - abs(rng.gauss(0, vol / 2)))
        out.append(Candle(ts, o, h, low, c, abs(rng.gauss(1000, 300))))
        price = c
        ts += step
        i += 1
    return out


class DemoSource:
    name = "demo"

    def __init__(self, now_fn=time.time):
        self.now_fn = now_fn

    async def fetch_klines(self, symbol: str, tf: str, limit: int) -> list[Candle]:
        return synthetic_series(symbol, tf, int(self.now_fn()))[-limit:]

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        s = synthetic_series(symbol, "4h", int(self.now_fn()))  # 與 K 線同一序列，價格才一致
        last, prev = s[-1].close, s[-7].close
        return {"price": last, "change_24h_pct": (last / prev - 1) * 100,
                "funding_rate": None, "open_interest_usd": None}
