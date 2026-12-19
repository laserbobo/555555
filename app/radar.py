"""小幣雷達（R005、R008 選幣邏輯；使用者 2026-12-08 要求「其他小幣也要」）。

每輪從幣安合約公開介面動態挑出值得留意的小幣，只做資金異動監控，不跑策略訊號
（策略只在固定標的上跑，且要通過扣成本的回測驗證）。

三層（門檻都可用環境變數調整，見 .env.example）：
A. 全市場輕掃描：每輪只打 2 個批次介面（全部合約 24h 行情、全部資金費率），涵蓋所有合格永續合約，
   標出「24h 大幅移動」「資金費率極端」。
B. 候選：成交額前 RADAR_CANDIDATES 名 ＋ 漲跌幅最大的幾名，再逐一抓持倉量歷史與多空比
   （每幣 3 次請求），套用與固定標的相同的異動規則（小幣門檻）。
C. 深入：排名前 RADAR_DEEP 名再抓 4H K 線，計算四道門市場狀態（只看狀態，不發布策略訊號）。
合格條件：幣安 USDT 永續、TRADING、標的為加密貨幣、上市滿 RADAR_MIN_AGE_DAYS 天、
24h 成交額 ≥ RADAR_MIN_TURNOVER_USD、不在固定標的與自選清單（那些已完整監控）。
防追高：24 小時已漲跌超過 15% 標示「已大幅移動」，不當作早期訊號。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.flows import BASE, detect_events, quadrant
from app.sources.base import SourceError, get_json
from app.state import market_state

MOVERS = 10               # 候選另外加入漲跌幅最大的幾名
BIG_MOVE_PCT = 15.0
FUNDING_EXTREME = 0.001   # 單期資金費率 ±0.1% 視為極端
GROUP = "alt"
PREFIX = "radar:"   # 存進 flow_events.market 時的前綴，和固定標的區分


def eligible(exchange_info: dict, tickers: list[dict], exclude: set[str], now: int,
             min_age_days: int, min_turnover: float) -> list[dict]:
    """純函式：合格合約，依成交額排序。"""
    ok: dict[str, dict] = {}
    for s in exchange_info.get("symbols", []):
        if (s.get("contractType") != "PERPETUAL" or s.get("quoteAsset") != "USDT"
                or s.get("status") != "TRADING"):
            continue
        if s.get("underlyingType") not in (None, "COIN"):
            continue
        onboard = int(s.get("onboardDate") or 0) // 1000
        if onboard and now - onboard < min_age_days * 86400:
            continue
        if s.get("baseAsset") in exclude:
            continue
        ok[s["symbol"]] = s
    rows = []
    for t in tickers:
        info = ok.get(t.get("symbol"))
        if not info:
            continue
        turnover = float(t.get("quoteVolume") or 0)
        price = float(t.get("lastPrice") or 0)
        if turnover < min_turnover or price <= 0:
            continue
        rows.append({"symbol": t["symbol"], "coin": info["baseAsset"], "price": price,
                     "change_24h_pct": float(t.get("priceChangePercent") or 0),
                     "turnover_usd": turnover})
    rows.sort(key=lambda r: r["turnover_usd"], reverse=True)
    return rows


def candidates(rows: list[dict], n: int) -> list[dict]:
    """成交額前 n 名 ＋ 漲跌幅最大的 MOVERS 名（去重）。"""
    out = rows[:n]
    seen = {r["symbol"] for r in out}
    for r in sorted(rows, key=lambda r: abs(r["change_24h_pct"]), reverse=True):
        if len(out) >= n + MOVERS:
            break
        if r["symbol"] not in seen:
            out.append(r)
            seen.add(r["symbol"])
    return out


def light_flags(r: dict) -> list[str]:
    flags = []
    if abs(r["change_24h_pct"]) >= BIG_MOVE_PCT:
        flags.append("24h 大漲" if r["change_24h_pct"] > 0 else "24h 大跌")
    f = r.get("funding_last")
    if f is not None and abs(f) >= FUNDING_EXTREME:
        flags.append("資金費率極端（多方付費）" if f > 0 else "資金費率極端（空方付費）")
    return flags


def rank(rows: list[dict], max_coins: int) -> list[dict]:
    """依持倉量 24h 變化幅度（有資料者優先）排序，取前 max_coins。"""
    def key(r: dict) -> tuple:
        v = r.get("oi_24h")
        return (v is not None, abs(v or 0), r["turnover_usd"])
    out = sorted(rows, key=key, reverse=True)[:max_coins]
    for r in out:
        move = r["change_24h_pct"] / 100
        r["chased"] = abs(move) >= BIG_MOVE_PCT / 100
        r["quadrant"] = quadrant(move, r["oi_24h"]) if r.get("oi_24h") is not None else None
        r["flags"] = light_flags(r)
    return out


async def _coin_flow(client: httpx.AsyncClient, symbol: str) -> dict[str, Any]:
    out: dict[str, Any] = {}

    async def safe(path: str, params: dict) -> Any:
        try:
            return await get_json(client, BASE + path, params)
        except SourceError:
            return None
    oi = await safe("/futures/data/openInterestHist", {"symbol": symbol, "period": "1h", "limit": 25})
    if isinstance(oi, list) and len(oi) >= 2:
        vals = [float(x["sumOpenInterestValue"]) for x in oi]
        out["oi_usd"] = vals[-1]
        for h in (3, 24):
            if len(vals) > h and vals[-1 - h] > 0:
                out[f"oi_{h}h"] = vals[-1] / vals[-1 - h] - 1
        low = min(vals)
        out["oi_multiple"] = vals[-1] / low if low > 0 else None
    g = await safe("/futures/data/globalLongShortAccountRatio", {"symbol": symbol, "period": "1h", "limit": 1})
    if isinstance(g, list) and g:
        out["retail_ls"] = float(g[-1]["longShortRatio"])
    t = await safe("/futures/data/topLongShortPositionRatio", {"symbol": symbol, "period": "1h", "limit": 1})
    if isinstance(t, list) and t:
        out["top_ls"] = float(t[-1]["longShortRatio"])
    return out


_INFO: dict[str, Any] = {"ts": 0, "data": None}


def _tick_of(x: dict) -> str | None:
    for f in x.get("filters") or []:
        if f.get("filterType") == "PRICE_FILTER" and f.get("tickSize"):
            return f["tickSize"]
    return None


def ticks() -> dict[str, str]:
    """幣安合約各 symbol 的最小跳動單位（tickSize，字串），來自最近一次 exchangeInfo。"""
    d = _INFO["data"] or {}
    return {x["symbol"]: x["tick"] for x in d.get("symbols", []) if x.get("tick")}


async def _exchange_info(client: httpx.AsyncClient, now: int) -> dict:
    """合約清單 6 小時更新一次，只留需要的欄位（原始回應很大）。"""
    if _INFO["data"] is None or now - _INFO["ts"] > 6 * 3600:
        raw = await get_json(client, BASE + "/fapi/v1/exchangeInfo", {})
        keep = ("symbol", "baseAsset", "quoteAsset", "contractType", "status", "underlyingType",
                "onboardDate")
        _INFO["data"] = {"symbols": [{**{k: x.get(k) for k in keep}, "tick": _tick_of(x)} for x in raw.get("symbols", [])]}
        _INFO["ts"] = now
    return _INFO["data"]


async def scan(client: httpx.AsyncClient, settings, exclude: set[str], now: int | None = None,
               klines_fn=None) -> dict:
    """klines_fn(symbol) -> 4H K 線（給第 C 層用）；None 則略過四道門。"""
    now = int(now or time.time())
    info = await _exchange_info(client, now)
    tickers = await get_json(client, BASE + "/fapi/v1/ticker/24hr", {})
    premium = await get_json(client, BASE + "/fapi/v1/premiumIndex", {})
    funding = {p["symbol"]: float(p.get("lastFundingRate") or 0) for p in premium
               if isinstance(p, dict) and "symbol" in p}
    prem = {}   # R013 I-043：永續對指數溢價（標記價／指數價 − 1）
    for p in premium:
        try:
            if isinstance(p, dict) and float(p.get("indexPrice") or 0) > 0:
                prem[p["symbol"]] = float(p["markPrice"]) / float(p["indexPrice"]) - 1
        except (KeyError, ValueError, TypeError):
            pass
    prices = {t["symbol"][:-4]: float(t.get("lastPrice") or 0) for t in tickers
              if t.get("symbol", "").endswith("USDT")}
    rows = eligible(info, tickers, exclude, now, settings.radar_min_age_days,
                    settings.radar_min_turnover_usd)
    from app.flows import funding_intervals
    ivs = await funding_intervals(client)
    for r in rows:   # 換算成 8 小時口徑（I-031）：1h／4h 結算的幣，單次費率要乘上 8／週期才能和門檻比較
        raw = funding.get(r["symbol"])
        r["funding_last"] = None if raw is None else raw * 8 / ivs.get(r["symbol"], 8)
        r["premium"] = prem.get(r["symbol"])
    light = [{"coin": r["coin"], "price": r["price"], "change_24h_pct": r["change_24h_pct"],
              "turnover_usd": r["turnover_usd"], "flags": light_flags(r)}
             for r in rows if light_flags(r)]
    light.sort(key=lambda x: abs(x["change_24h_pct"]), reverse=True)
    light = light[:40]
    cand = candidates(rows, settings.radar_candidates)
    from app import r013
    for r in cand:
        r.update(await _coin_flow(client, r["symbol"]))
        try:  # R013 I-043：點火（60 分鐘急拉放量）＋空頭擁擠；只顯示＋往後追蹤，不通知、不開單
            kl = await get_json(client, BASE + "/fapi/v1/klines", {"symbol": r["symbol"], "interval": "1h", "limit": 170})
            r["ignite_info"] = r013.ignition(kl, now) if isinstance(kl, list) else None
        except SourceError:
            r["ignite_info"] = None
        r["crowd"] = r013.crowd(r)
        await asyncio.sleep(0.1)  # 溫和請求，避開頻率限制
    ignite = [{"coin": r["coin"], "price": r["price"], "change_24h_pct": r["change_24h_pct"],
               "ignite_info": r["ignite_info"], "crowd": r["crowd"]}
              for r in cand if (r.get("ignite_info") or {}).get("ignite")]
    ranked = rank(cand, settings.radar_max_coins)
    if klines_fn is not None:
        for r in ranked[:settings.radar_deep]:
            try:
                bars = [c for c in await klines_fn(r["symbol"]) if c.ts + 14400 <= now]
                r["panel"] = market_state(bars, [], 14400)
            except Exception as e:  # noqa: BLE001
                r["panel"] = {"status": "資料不足", "error": str(e)[:80]}
    return {"ts": now, "coins": ranked, "light": light, "eligible": len(rows), "demo": False,
            "prices": prices, "rules": _rules(settings), "ignite": ignite}


def _rules(settings) -> dict:
    return {"min_age_days": settings.radar_min_age_days,
            "min_turnover_usd": settings.radar_min_turnover_usd,
            "candidates": settings.radar_candidates, "max_coins": settings.radar_max_coins,
            "deep": settings.radar_deep, "interval_sec": settings.radar_interval_sec}


def demo_scan(settings, now: int | None = None) -> dict:
    """示範模式用的固定假資料（網頁有示範標示）。"""
    now = int(now or time.time())
    sample = [("DEMOA", 0.42, 12.5, 180e6, 0.22, 1.6, 0.0004, 1.8, 1.2),
              ("DEMOB", 1.85, -6.1, 95e6, 0.12, 1.3, -0.0009, 0.9, 0.8),
              ("DEMOC", 0.0071, 24.0, 60e6, 0.35, 2.1, 0.0011, 2.4, 1.5)]
    rows = [{"symbol": c + "USDT", "coin": c, "price": p, "change_24h_pct": ch, "turnover_usd": tv,
             "oi_24h": oi, "oi_3h": oi / 4, "oi_multiple": m, "funding_last": f,
             "retail_ls": rl, "top_ls": tl} for c, p, ch, tv, oi, m, f, rl, tl in sample]
    ranked = rank(rows, settings.radar_max_coins)
    return {"ts": now, "coins": ranked, "light": [{"coin": r["coin"], "price": r["price"],
            "change_24h_pct": r["change_24h_pct"], "turnover_usd": r["turnover_usd"], "flags": r["flags"]}
            for r in ranked if r["flags"]], "eligible": len(rows), "demo": True,
            "prices": {r["coin"]: r["price"] for r in rows}, "rules": _rules(settings)}


def radar_events(coin: dict) -> list[dict]:
    """把雷達資料套進與固定標的相同的異動規則（小幣門檻）。"""
    flow = {k: coin.get(k) for k in ("oi_3h", "oi_24h", "top_ls", "retail_ls")}
    return detect_events(GROUP, flow, coin["price"], coin["change_24h_pct"])


def update_outcomes(store, prices: dict[str, float], now: int) -> None:
    """雷達事件的事後表現：用每輪（約 15 分鐘）快照的價格近似，最大漲跌為快照取樣值。"""
    for ev in store.flows(pending_only=True, limit=500):
        if not ev["market"].startswith(PREFIX) or not ev["price"]:
            continue
        p = prices.get(ev["market"][len(PREFIX):])
        if not p:
            continue
        age = now - ev["ts"]
        chg = (p / ev["price"] - 1) * 100
        data: dict[str, Any] = {"max_up_pct": max(ev["max_up_pct"] or 0.0, chg),
                                "max_down_pct": min(ev["max_down_pct"] or 0.0, chg)}
        if age >= 4 * 3600 and ev["price_4h"] is None:
            data["price_4h"] = p
        if age >= 24 * 3600:
            data["price_24h"] = p
            data["done"] = 1
        store.update_flow_outcome(ev["id"], data)
