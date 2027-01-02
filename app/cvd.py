"""資金流（CVD）標籤：只作顯示，不影響通知、模擬單、評分或任何判斷（使用者 2026-12-17）。

訊號收盤前 24 根已收盤的幣安合約 1H K 線：
    每根 CVD 增量 ＝ 主動買量 − 主動賣量 ＝ taker_buy − (volume − taker_buy)
    24 小時 CVD ＝ 增量加總；比例 ＝ CVD ÷ 總成交量（−1～+1）。
- |比例| < 2%：主動買賣大致持平 → 中性。
- 做多：CVD > 0（主動買盤增加）＝有利，CVD < 0 ＝不利；做空反過來。
- 再看 24 小時價格方向：和 CVD 同向＝「同向」，相反＝「背離」。
只用合約，不用現貨；沒有圖表、沒有回測。
"""
from __future__ import annotations

import httpx

from app.sources.base import get_json

BASE = "https://fapi.binance.com"
STEP = 3600
HOURS = 24
FLAT = 0.02


def compute(bars: list[tuple[int, float, float, float, float]], direction: str, anchor: int) -> dict | None:
    """bars：(開盤秒, 開盤價, 收盤價, 成交量, 主動買量)，時間遞增；anchor：訊號 K 線收盤秒。"""
    bars = [b for b in bars if b[0] + STEP <= anchor][-HOURS:]
    if len(bars) < HOURS or bars[-1][0] + STEP != anchor:
        return None
    vol = sum(b[3] for b in bars)
    if vol <= 0 or bars[0][1] <= 0:
        return None
    delta = sum(2 * b[4] - b[3] for b in bars)
    ratio = delta / vol
    price = bars[-1][2] / bars[0][1] - 1
    return {"ratio": ratio, "price": price, "hours": HOURS, "at": anchor, **verdict(ratio, price, direction)}


def verdict(ratio: float, price: float, direction: str) -> dict:
    up = "上漲" if price >= 0 else "下跌"
    if abs(ratio) < FLAT:
        return {"word": "中性", "text": f"近24小時主動買賣大致持平（價格{up}）"}
    buy = ratio > 0
    good = buy == (direction == "LONG")
    flow = "主動買盤增加" if buy else "主動買盤減少"
    word = "有利" if good else "不利"
    if buy == (price >= 0):
        return {"word": word, "text": f"近24小時{flow}，與價格同向"}
    return {"word": word, "text": f"價格{up}但{flow}（背離）"}


def line(c: dict | None) -> str | None:
    """Telegram 一行：資金流：近24小時主動買盤增加，與價格同向（有利）。只顯示。"""
    if not c or not c.get("text"):
        return None
    return f"資金流：{c['text']}（{c['word']}）"


async def fetch_cvd(client: httpx.AsyncClient, symbol: str, direction: str, anchor: int) -> dict | None:
    kl = await get_json(client, BASE + "/fapi/v1/klines",
                        {"symbol": symbol, "interval": "1h", "limit": HOURS + 2, "endTime": anchor * 1000 - 1})
    if not isinstance(kl, list):
        return None
    bars = [(int(k[0]) // 1000, float(k[1]), float(k[4]), float(k[5]), float(k[9])) for k in kl]
    return compute(bars, direction, anchor)
