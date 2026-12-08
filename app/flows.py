"""資金異動（R005、R002、R008）：持倉量（OI）多時間窗變化、資金費率累計、多空比、主動買賣比。

資料來自幣安公開期貨數據介面（無需金鑰）；拿不到的欄位標示為無資料，不填假數。
異動規則（固定門檻，非建議）：
- OI 3 小時變化 ≥ 門檻，或 24 小時變化 ≥ 門檻 → 「持倉異動」，並依價格與 OI 同向／反向標示：
  價漲＋OI 增 → 新多單進場；價跌＋OI 增 → 新空單進場；價漲＋OI 減 → 空單回補；價跌＋OI 減 → 多單平倉。
- 近 3 天資金費率累計 ≥ +0.15% → 多方擁擠；≤ −0.15% → 空方擁擠。
- 防追高：24 小時已漲跌超過門檻時加註「已大幅移動，不當作早期訊號」。
同一市場同一類型 6 小時內只記錄一次；每則異動之後追蹤 4 小時、24 小時的價格表現。
"""
from __future__ import annotations

from typing import Any

import httpx

from app.sources.base import SourceError, get_json

BASE = "https://fapi.binance.com"
THRESHOLDS = {
    "crypto": {"oi_3h": 0.05, "oi_24h": 0.15, "move_24h": 0.10},
    "alt": {"oi_3h": 0.10, "oi_24h": 0.30, "move_24h": 0.15},   # 小幣波動大，門檻放寬
    "gold": {"oi_3h": 0.03, "oi_24h": 0.10, "move_24h": 0.03},
    "oil": {"oi_3h": 0.03, "oi_24h": 0.10, "move_24h": 0.05},
}
FUNDING_CROWDED = 0.0015
COOLDOWN_SEC = 6 * 3600


async def fetch_flow(client: httpx.AsyncClient, symbol: str) -> dict[str, Any]:
    out: dict[str, Any] = {"source": "binance"}

    async def safe(path: str, params: dict) -> Any:
        try:
            return await get_json(client, BASE + path, params)
        except SourceError as e:
            out.setdefault("errors", []).append(f"{path}：{e}")
            return None

    oi = await safe("/futures/data/openInterestHist", {"symbol": symbol, "period": "1h", "limit": 25})
    if isinstance(oi, list) and len(oi) >= 2:
        vals = [float(x["sumOpenInterestValue"]) for x in oi]
        last = vals[-1]
        out["oi_usd"] = last
        for h in (3, 6, 24):
            if len(vals) > h and vals[-1 - h] > 0:
                out[f"oi_{h}h"] = last / vals[-1 - h] - 1
        out["oi_ts"] = int(oi[-1]["timestamp"]) // 1000
    fr = await safe("/fapi/v1/fundingRate", {"symbol": symbol, "limit": 9})
    if isinstance(fr, list) and fr:
        out["funding_3d"] = sum(float(x["fundingRate"]) for x in fr)
        out["funding_last"] = float(fr[-1]["fundingRate"])
    g = await safe("/futures/data/globalLongShortAccountRatio", {"symbol": symbol, "period": "1h", "limit": 1})
    if isinstance(g, list) and g:
        out["retail_ls"] = float(g[-1]["longShortRatio"])
    t = await safe("/futures/data/topLongShortPositionRatio", {"symbol": symbol, "period": "1h", "limit": 1})
    if isinstance(t, list) and t:
        out["top_ls"] = float(t[-1]["longShortRatio"])
    tk = await safe("/futures/data/takerlongshortRatio", {"symbol": symbol, "period": "1h", "limit": 4})
    if isinstance(tk, list) and tk:
        buy = sum(float(x["buyVol"]) for x in tk)
        sell = sum(float(x["sellVol"]) for x in tk)
        out["taker_buy_ratio_4h"] = buy / sell if sell else None
    return out


def quadrant(price_chg: float, oi_chg: float) -> str:
    if oi_chg >= 0:
        return "新多單進場" if price_chg >= 0 else "新空單進場"
    return "空單回補" if price_chg >= 0 else "多單平倉"


def detect_events(group: str, flow: dict, price: float | None,
                  change_24h_pct: float | None) -> list[dict]:
    th = THRESHOLDS[group]
    events = []
    move = (change_24h_pct or 0) / 100
    chased = abs(move) >= th["move_24h"]
    for win, key in ((3, "oi_3h"), (24, "oi_24h")):
        v = flow.get(f"oi_{win}h")
        if v is None or abs(v) < th[key]:
            continue
        q = quadrant(move, v)
        reasons = [f"近 {win} 小時持倉量（OI）{v * 100:+.1f}%（門檻 ±{th[key] * 100:.0f}%）",
                   f"24 小時價格 {move * 100:+.2f}% → {q}"]
        if flow.get("top_ls") is not None and flow.get("retail_ls") is not None:
            reasons.append(f"大戶多空比 {flow['top_ls']:.2f}、散戶多空比 {flow['retail_ls']:.2f}")
        if chased:
            reasons.append(f"24 小時已移動 {move * 100:+.1f}%，屬已發生的行情，不當作早期訊號")
        events.append({"kind": f"oi_{win}h", "label": ("已大幅移動・" if chased else "") + q,
                       "direction": "LONG" if move >= 0 else "SHORT", "price": price,
                       "reasons": reasons, "chased": chased})
        break  # 3 小時與 24 小時同時觸發時只記一次
    f3 = flow.get("funding_3d")
    if f3 is not None and abs(f3) >= FUNDING_CROWDED:
        side = "多方擁擠（多單付費給空單）" if f3 > 0 else "空方擁擠（空單付費給多單）"
        events.append({"kind": "funding", "label": side, "direction": "LONG" if f3 > 0 else "SHORT",
                       "price": price, "chased": False,
                       "reasons": [f"近 3 天資金費率累計 {f3 * 100:+.3f}%（門檻 ±{FUNDING_CROWDED * 100:.2f}%）",
                                   "擁擠的一方容易被反向行情清算，留意反轉風險"]})
    return events
