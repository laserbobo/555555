"""幣安 U 本位永續公開 API（無需金鑰）。美國等受限地區的機房 IP 會收到 HTTP 451。"""
from __future__ import annotations

import asyncio

from typing import Any

import httpx

from app.indicators import Candle
from app.sources.base import SourceError, get_json, normalise

BASE = "https://fapi.binance.com"


def parse_klines(payload: Any) -> list[Candle]:
    if not isinstance(payload, list):
        raise SourceError("幣安 K 線格式不符")
    out = []
    for row in payload:
        out.append(Candle(int(row[0]) // 1000, float(row[1]), float(row[2]),
                          float(row[3]), float(row[4]), float(row[5]),
                          float(row[9]) if len(row) > 9 else None))
    return normalise(out)


class BinanceSource:
    name = "binance"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch_klines(self, symbol: str, tf: str, limit: int) -> list[Candle]:
        out: list[Candle] = []
        end: int | None = None
        while len(out) < limit:
            params: dict[str, Any] = {"symbol": symbol, "interval": tf,
                                      "limit": min(1500, limit - len(out))}
            if end is not None:
                params["endTime"] = end
            page = parse_klines(await get_json(self.client, f"{BASE}/fapi/v1/klines", params))
            if not page:
                break
            out = page + out
            end = page[0].ts * 1000 - 1
            if len(page) < params["limit"]:
                break
            await asyncio.sleep(0.25)  # 長歷史分頁下載：放慢一點，避免超過交易所頻率限制
        return normalise(out)

    async def fetch_price(self, symbol: str) -> float:
        """只要最新成交價（持倉浮動損益用，比 fetch_ticker 少兩次請求）。"""
        t = await get_json(self.client, f"{BASE}/fapi/v1/ticker/price", {"symbol": symbol})
        return float(t["price"])

    async def fetch_all_prices(self) -> dict[str, float]:
        """所有合約的最新成交價，一次請求（權重 2）；網頁現價每 5 秒用這個，不用一檔一檔要。"""
        rows = await get_json(self.client, f"{BASE}/fapi/v1/ticker/price", {})
        return {r["symbol"]: float(r["price"]) for r in rows if r.get("price")}

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        t = await get_json(self.client, f"{BASE}/fapi/v1/ticker/24hr", {"symbol": symbol})
        price = float(t["lastPrice"])
        info: dict[str, Any] = {"price": price,
                                "change_24h_pct": float(t["priceChangePercent"])}
        try:
            p = await get_json(self.client, f"{BASE}/fapi/v1/premiumIndex", {"symbol": symbol})
            info["funding_rate"] = float(p["lastFundingRate"])
        except (SourceError, KeyError, ValueError):
            info["funding_rate"] = None
        try:
            o = await get_json(self.client, f"{BASE}/fapi/v1/openInterest", {"symbol": symbol})
            info["open_interest_usd"] = float(o["openInterest"]) * price
        except (SourceError, KeyError, ValueError):
            info["open_interest_usd"] = None
        return info
