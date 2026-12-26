"""多周期共振（R017／I-048）：只作顯示，不影響通知、模擬單或任何判斷（使用者 2026-12-16）。

訊號發布時，以訊號 K 線收盤時間為基準，用已收盤的 30 分鐘 K 線看 4 個週期的漲跌：
    30m＝最近 1 根、1h＝最近 2 根、2h＝最近 4 根、4h＝最近 8 根 30m K 線的價格變化。
- 共振 N/4：4 個週期裡，有幾個和訊號方向同向（做多看上漲、做空看下跌）。
- 主導週期：漲跌幅 ÷ √(週期長度) 最大的那個（長週期本來就容易動得多，所以要打折比較）。
- 持倉變化：主導週期內價格方向＋持倉量（OI）變化 → 新多增倉／新空增倉／空頭平倉／多頭平倉。
  OI 用幣安 30 分鐘持倉量歷史；拿不到就不標。
概念取自 JIM 看的「短線異動榜」截圖（無原始碼），定義是我們自己訂的。
"""
from __future__ import annotations

import math
from typing import Any

import httpx

from app.sources.base import SourceError, get_json

BASE = "https://fapi.binance.com"
STEP = 1800
WINDOWS = (("30m", 1), ("1h", 2), ("2h", 4), ("4h", 8))


def position_tag(price_chg: float, oi_chg: float) -> str:
    if oi_chg >= 0:
        return "新多增倉" if price_chg >= 0 else "新空增倉"
    return "空頭平倉" if price_chg >= 0 else "多頭平倉"


def compute(bars: list[tuple[int, float]], oi: list[tuple[int, float]], direction: str, anchor: int) -> dict | None:
    """bars：(開盤秒, 收盤價) 已收盤 30m K 線，時間遞增；oi：(秒, 持倉量 USD)；anchor：訊號 K 線收盤秒。"""
    bars = [b for b in bars if b[0] + STEP <= anchor]
    if len(bars) < 9 or bars[-1][0] + STEP != anchor:
        return None
    last = bars[-1][1]
    chg: dict[str, float] = {}
    for name, k in WINDOWS:
        ref = bars[-1 - k][1]
        if ref <= 0:
            return None
        chg[name] = last / ref - 1
    sgn = 1 if direction == "LONG" else -1
    n = sum(1 for v in chg.values() if v * sgn > 0)
    lead, k = max(WINDOWS, key=lambda w: abs(chg[w[0]]) / math.sqrt(w[1]))
    out: dict[str, Any] = {"n": n, "of": len(WINDOWS), "chg": chg, "lead": lead, "at": anchor}
    pts = sorted(p for p in oi if p[0] <= anchor)
    now_oi = pts[-1] if pts and anchor - pts[-1][0] <= STEP else None
    before = [p for p in pts if p[0] <= anchor - k * STEP]
    if now_oi and before and before[-1][1] > 0 and anchor - k * STEP - before[-1][0] <= STEP:
        o = now_oi[1] / before[-1][1] - 1
        out["oi_chg"] = o
        out["tag"] = position_tag(chg[lead], o)
    return out


async def fetch_mtf(client: httpx.AsyncClient, symbol: str, direction: str, anchor: int) -> dict | None:
    end = anchor * 1000 - 1
    kl = await get_json(client, BASE + "/fapi/v1/klines",
                        {"symbol": symbol, "interval": "30m", "limit": 12, "endTime": end})
    if not isinstance(kl, list):
        return None
    bars = [(int(k[0]) // 1000, float(k[4])) for k in kl]
    try:
        o = await get_json(client, BASE + "/futures/data/openInterestHist",
                           {"symbol": symbol, "period": "30m", "limit": 12, "endTime": anchor * 1000})
        oi = [(int(x["timestamp"]) // 1000, float(x["sumOpenInterestValue"])) for x in o] if isinstance(o, list) else []
    except (SourceError, KeyError, ValueError, TypeError):
        oi = []
    return compute(bars, oi, direction, anchor)


# 持倉變化對訊號方向的意思（網頁 app.js MTF_MEAN 同一套）
MEANING = {
    "新多增倉": ("上漲有新多單推動，漲勢較有力", "LONG"),
    "空頭平倉": ("上漲主要靠空單回補，漲勢較虛", None),
    "新空增倉": ("下跌有新空單推動，跌勢較有力", "SHORT"),
    "多頭平倉": ("下跌主要靠多單出場，跌勢較虛、可能接近尾聲", None),
}


def note(m: dict | None, direction: str) -> str | None:
    """有利／不利／順向但較虛／逆向但較虛。"""
    if not m or m.get("tag") not in MEANING:
        return None
    side = MEANING[m["tag"]][1]
    if side:
        return "有利" if side == direction else "不利"
    up = m["tag"] == "空頭平倉"
    return "順向但較虛" if (direction == "LONG") == up else "逆向但較虛"


def line(m: dict | None, direction: str) -> str | None:
    """Telegram 一行：多周期共振：3/4・新多增倉（有利）。只顯示。"""
    if not m or m.get("n") is None:
        return None
    out = f"多周期共振：{m['n']}/{m.get('of', 4)}"
    if m.get("tag"):
        out += f"・{m['tag']}（{note(m, direction)}）"
    return out
