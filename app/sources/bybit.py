"""Bybit USDT 永續（linear）公開 API（無需金鑰）。"""
from __future__ import annotations

from typing import Any

import httpx

from app.indicators import Candle
from app.sources.base import SourceError, get_json, normalise

BASE = "https://api.bybit.com"
INTERVAL = {"15m": "15", "1h": "60", "4h": "240", "1d": "D"}


def _result(payload: Any) -> dict:
    if not isinstance(payload, dict) or payload.get("retCode") != 0:
        msg = payload.get("retMsg") if isinstance(payload, dict) else "格式不符"
        raise SourceError(f"Bybit 回應錯誤：{msg}")
    return payload.get("result") or {}


def parse_kline(payload: Any) -> list[Candle]:
    out = []
    for row in _result(payload).get("list") or []:
        # [start, open, high, low, close, volume, turnover]
        out.append(Candle(int(row[0]) // 1000, float(row[1]), float(row[2]),
                          float(row[3]), float(row[4]), float(row[5])))
    return normalise(out)


class BybitSource:
    name = "bybit"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch_klines(self, symbol: str, tf: str, limit: int) -> list[Candle]:
        out: list[Candle] = []
        end: int | None = None
        while len(out) < limit:
            params: dict[str, Any] = {"category": "linear", "symbol": symbol,
                                      "interval": INTERVAL[tf],
                                      "limit": min(1000, limit - len(out))}
            if end is not None:
                params["end"] = end
            page = parse_kline(await get_json(self.client, f"{BASE}/v5/market/kline", params))
            if not page:
                break
            out = page + out
            end = page[0].ts * 1000 - 1
            if len(page) < params["limit"]:
                break
        return normalise(out)

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        rows = _result(await get_json(self.client, f"{BASE}/v5/market/tickers",
                                      {"category": "linear", "symbol": symbol})).get("list") or []
        if not rows:
            raise SourceError("Bybit 查無此合約")
        t = rows[0]

        def f(key: str) -> float | None:
            try:
                return float(t[key])
            except (KeyError, TypeError, ValueError):
                return None

        pct = f("price24hPcnt")
        return {"price": f("lastPrice"),
                "change_24h_pct": pct * 100 if pct is not None else None,
                "funding_rate": f("fundingRate"),
                "open_interest_usd": f("openInterestValue")}
