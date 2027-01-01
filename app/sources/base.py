from __future__ import annotations

from typing import Any, Protocol

import httpx

from app.indicators import Candle

TF_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


class SourceError(Exception):
    """來源無法使用。blocked=True 代表被地區或 IP 封鎖（如 HTTP 451／403）。"""

    def __init__(self, message: str, *, status: int | None = None,
                 blocked: bool = False):
        super().__init__(message)
        self.status = status
        self.blocked = blocked


class Source(Protocol):
    name: str

    async def fetch_klines(self, symbol: str, tf: str, limit: int) -> list[Candle]:
        ...

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        ...


async def get_json(client: httpx.AsyncClient, url: str,
                   params: dict[str, Any] | None = None) -> Any:
    try:
        r = await client.get(url, params=params)
    except httpx.HTTPError as e:  # 連線錯誤、逾時
        raise SourceError(f"連線失敗：{type(e).__name__}") from e
    if r.status_code in (451, 403):
        raise SourceError(f"HTTP {r.status_code}（此主機 IP 或地區被拒）",
                          status=r.status_code, blocked=True)
    if r.status_code != 200:
        raise SourceError(f"HTTP {r.status_code}", status=r.status_code)
    try:
        return r.json()
    except ValueError as e:
        raise SourceError("回應不是 JSON") from e


def valid_candle(c: Candle) -> bool:
    return (c.open > 0 and c.close > 0 and c.low > 0
            and c.high >= max(c.open, c.close) and c.low <= min(c.open, c.close))


def normalise(candles: list[Candle]) -> list[Candle]:
    """依時間排序、去重、排除不合理的 K 線。"""
    seen: dict[int, Candle] = {}
    for c in candles:
        if valid_candle(c):
            seen[c.ts] = c
    return [seen[k] for k in sorted(seen)]
