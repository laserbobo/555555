"""OKX 永續合約公開 API（無需金鑰）。"""
from __future__ import annotations

from typing import Any

import httpx

from app.indicators import Candle
from app.sources.base import SourceError, get_json, normalise

BASE = "https://www.okx.com"
BAR = {"15m": "15m", "1h": "1H", "4h": "4H", "1d": "1Dutc"}


def _data(payload: Any) -> list:
    if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        msg = payload.get("msg") if isinstance(payload, dict) else "格式不符"
        raise SourceError(f"OKX 回應錯誤：{msg}")
    return payload.get("data") or []


def parse_candles(payload: Any) -> list[Candle]:
    out = []
    for row in _data(payload):
        # [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
        out.append(Candle(int(row[0]) // 1000, float(row[1]), float(row[2]),
                          float(row[3]), float(row[4]), float(row[5])))
    return normalise(out)


class OkxSource:
    name = "okx"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch_klines(self, symbol: str, tf: str, limit: int) -> list[Candle]:
        out: list[Candle] = []
        after: int | None = None
        while len(out) < limit:
            params: dict[str, Any] = {"instId": symbol, "bar": BAR[tf], "limit": 100}
            if after is not None:
                params["after"] = after
            page = parse_candles(await get_json(
                self.client, f"{BASE}/api/v5/market/history-candles", params))
            if not page:
                break
            out = page + out
            after = page[0].ts * 1000
            if len(page) < 100:
                break
        # history-candles 可能不含最新一根，補抓最近資料
        recent = parse_candles(await get_json(
            self.client, f"{BASE}/api/v5/market/candles",
            {"instId": symbol, "bar": BAR[tf], "limit": 100}))
        return normalise(out + recent)[-limit:]

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        t = _data(await get_json(self.client, f"{BASE}/api/v5/market/ticker", {"instId": symbol}))
        if not t:
            raise SourceError("OKX 查無此合約")
        last, open24 = float(t[0]["last"]), float(t[0]["open24h"])
        info: dict[str, Any] = {"price": last,
                                "change_24h_pct": (last / open24 - 1) * 100 if open24 else None}
        try:
            f = _data(await get_json(self.client, f"{BASE}/api/v5/public/funding-rate",
                                     {"instId": symbol}))
            info["funding_rate"] = float(f[0]["fundingRate"]) if f else None
        except (SourceError, KeyError, ValueError):
            info["funding_rate"] = None
        try:
            o = _data(await get_json(self.client, f"{BASE}/api/v5/public/open-interest",
                                     {"instType": "SWAP", "instId": symbol}))
            info["open_interest_usd"] = float(o[0]["oiUsd"]) if o else None
        except (SourceError, KeyError, ValueError):
            info["open_interest_usd"] = None
        return info
