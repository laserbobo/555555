"""資金異動（R005、R002、R008）：持倉量（OI）多時間窗變化、資金費率累計、多空比、主動買賣比。

資料來自幣安公開期貨數據介面（無需金鑰）；拿不到的欄位標示為無資料，不填假數。
異動規則（固定門檻，非建議）：
- OI 3 小時變化 ≥ 門檻，或 24 小時變化 ≥ 門檻 → 「持倉異動」，並依價格與 OI 同向／反向標示：
  價漲＋OI 增 → 新多單進場；價跌＋OI 增 → 新空單進場；價漲＋OI 減 → 空單回補；價跌＋OI 減 → 多單平倉。
- 近 3 天資金費率累計 ≥ +0.15% → 多方擁擠；≤ −0.15% → 空方擁擠。
  「近 3 天」以時間窗取資料（R011／I-031）：幣安各幣結算週期不同（1h／4h／8h，見 /fapi/v1/fundingInfo），
  固定取 9 筆只對 8h 結算的幣正確。單次費率另換算成 8h 口徑（funding_last_8h）與年化，評分用 8h 口徑。
- 多空比附 24 小時前的值（I-035），看大戶／散戶是在加多還是減多。
- 防追高：24 小時已漲跌超過門檻時加註「已大幅移動，不當作早期訊號」。
同一市場同一類型 6 小時內只記錄一次；每則異動之後追蹤 4 小時、24 小時的價格表現。
"""
from __future__ import annotations

import time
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
FUNDING_WINDOW_SEC = 3 * 86400
LS_STEP = 0.05   # 多空比 24 小時變化 ≥ 5% 才算「加多／減多」，否則「持平」
_FI: dict[str, Any] = {"ts": 0.0, "map": {}}


async def funding_intervals(client: httpx.AsyncClient) -> dict[str, int]:
    """幣安 fundingInfo：只列出非預設結算週期的幣（沒列出的就是 8 小時）。快取 1 小時；失敗沿用舊表。"""
    if _FI["map"] and time.time() - _FI["ts"] < 3600:
        return _FI["map"]
    try:
        d = await get_json(client, BASE + "/fapi/v1/fundingInfo")
        m = {x["symbol"]: int(x["fundingIntervalHours"]) for x in d
             if isinstance(x, dict) and x.get("symbol") and x.get("fundingIntervalHours")}
        if m:
            _FI.update(ts=time.time(), map=m)
    except (SourceError, ValueError, TypeError, KeyError):
        pass
    return _FI["map"]


def funding_summary(rows: list[dict], interval_h: int, now: float) -> dict[str, Any]:
    """rows：幣安 fundingRate 紀錄（時間遞增）。回傳近 3 天累計（按時間窗）、最新一次、8h 口徑、年化。"""
    out: dict[str, Any] = {"funding_interval_h": interval_h}
    since = (now - FUNDING_WINDOW_SEC) * 1000
    win = [float(x["fundingRate"]) for x in rows if float(x.get("fundingTime", 0)) >= since]
    if win:
        out["funding_3d"] = sum(win)
        out["funding_n"] = len(win)
    if rows:
        last = float(rows[-1]["fundingRate"])
        out["funding_last"] = last
        out["funding_last_8h"] = last * 8 / interval_h
        out["funding_apr"] = last * (24 / interval_h) * 365
    return out


def ls_trend(now: float | None, before: float | None) -> str | None:
    if now is None or not before:
        return None
    ch = now / before - 1
    return "加多" if ch >= LS_STEP else "減多" if ch <= -LS_STEP else "持平"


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
    now = time.time()
    ivs = await funding_intervals(client)
    fr = await safe("/fapi/v1/fundingRate", {"symbol": symbol, "limit": 100,
                                             "startTime": int((now - FUNDING_WINDOW_SEC - 3600) * 1000)})
    if isinstance(fr, list) and fr:
        out.update(funding_summary(fr, ivs.get(symbol, 8), now))
    for key, path in (("retail_ls", "globalLongShortAccountRatio"), ("top_ls", "topLongShortPositionRatio")):
        g = await safe(f"/futures/data/{path}", {"symbol": symbol, "period": "1h", "limit": 25})
        if isinstance(g, list) and g:
            out[key] = float(g[-1]["longShortRatio"])
            if len(g) >= 25:
                out[key + "_24h"] = float(g[0]["longShortRatio"])
                out[key + "_trend"] = ls_trend(out[key], out[key + "_24h"])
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
            reasons.append(f"大戶多空比 {flow['top_ls']:.2f}{_ls_note(flow, 'top_ls')}、"
                           f"散戶多空比 {flow['retail_ls']:.2f}{_ls_note(flow, 'retail_ls')}")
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
                       "reasons": [f"近 3 天資金費率累計 {f3 * 100:+.3f}%（門檻 ±{FUNDING_CROWDED * 100:.2f}%；"
                                   f"每 {flow.get('funding_interval_h', 8)} 小時結算）",
                                   "擁擠的一方容易被反向行情清算，留意反轉風險"]})
    return events


def _ls_note(flow: dict, key: str) -> str:
    b, t = flow.get(key + "_24h"), flow.get(key + "_trend")
    return f"（24h 前 {b:.2f}，{t}）" if b and t else ""


async def fetch_liq(client: httpx.AsyncClient, symbol: str) -> dict | None:
    """爆倉密集帶估算用的資料：1H K 線（含主動買入量）＋ 1H 持倉量歷史（I-034，只作顯示）。"""
    from app.studies import LIQ_WINDOW, liq_snapshot
    n = LIQ_WINDOW + 2
    kl = await get_json(client, BASE + "/fapi/v1/klines", {"symbol": symbol, "interval": "1h", "limit": n})
    oi = await get_json(client, BASE + "/futures/data/openInterestHist", {"symbol": symbol, "period": "1h", "limit": n})
    if not isinstance(kl, list) or not isinstance(oi, list):
        return None
    now_ms = time.time() * 1000
    kl = [k for k in kl if int(k[0]) + 3600_000 <= now_ms]   # 只用已收盤
    return liq_snapshot(kl, oi)
