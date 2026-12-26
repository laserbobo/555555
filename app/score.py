"""加密版衛寶評分（R010，使用者 2026-12-09 確認：只試算，不影響通知與模擬單）。

總分 0–100 = 方向分（基準 50）＋ 進場品質分（最多 +15），且不得超過方向分 +15；再被上限規則壓分。
- 方向分（全部以 4H 計，與訊號方向同向加分、反向扣分）：
  價格相對 EMA20 ±5、EMA50 ±4、EMA200 ±3；EMA20／EMA50 排列 ±8；價格結構（HH/HL、LH/LL）±15；
  突破／跌破前一個擺動點 ±8；相對 BTC 強弱（近 20 根報酬差換成 0–100 的 RS）(RS−50)×0.3；
  放量（量比 ≥ 1.5）且 K 線順向 ±4；持倉量 24h 與價格同向 +3／背離 −3（只有即時資料）。
- 品質分：訊號 K 線收在順向 30% 內 +5；量 ≥ 20 根均量 +5；下一根 1H 收盤順向（確認）+5。
- 上限：方向分 < 70 → 84；1H 尚未確認 → 89；追價（4H RSI > 75／< 25，或離 EMA20 > 3 ATR）→ 84；
  1H RSI 70–80（空單 20–30）→ 92，> 80（< 20）→ 84；資金費率同向過熱 > 0.05%/8h → 89、> 0.1% → 84；
  大戶／散戶多空比同向極端（> 2.5 或 < 0.4）→ 89（後兩項只有即時資料）。
回測沒有歷史資金費率、持倉量、多空比，這三項在回測裡不計（照實標示）。
"""
from __future__ import annotations

from app.indicators import Candle, atr, ema, rsi
from app.state import structure_trend, swings

NO_RS = {"BTC", "XAU", "CL"}


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def score_signal(candles: list[Candle], direction: str, market: str = "",
                 btc_close: dict | None = None, h1_after: list[Candle] | None = None,
                 h1_before: list[Candle] | None = None, flow: dict | None = None) -> dict:
    """candles：到訊號 K 線為止的 4H；btc_close：{ts: BTC 4H 收盤}；h1_after：訊號收盤後的 1H（第一根用來確認）；
    h1_before：訊號收盤前的 1H（算 1H RSI）；flow：即時資金數據（funding_rate、oi_change_24h_pct、price_change_24h_pct、ls_ratio）。"""
    cs = candles[-600:]
    if len(cs) < 220:
        return {"score": None, "note": "資料不足"}
    sg = 1 if direction == "LONG" else -1
    closes = [c.close for c in cs]
    c = cs[-1]
    price = c.close
    e20, e50, e200 = ema(closes, 20)[-1], ema(closes, 50)[-1], ema(closes, 200)[-1]
    a = atr(cs[-200:], 14)[-1] or 0.0
    parts: dict[str, float] = {}
    d = 50.0

    def add(key: str, cond: int, w: float) -> None:
        nonlocal d
        v = w * cond * sg
        parts[key] = v
        d += v
    add("EMA20", 1 if price > e20 else -1, 5)
    add("EMA50", 1 if price > e50 else -1, 4)
    add("EMA200", 1 if price > e200 else -1, 3)
    add("EMA20/50 排列", 1 if e20 > e50 else -1, 8)
    hs, ls = swings(cs[-180:])
    st = structure_trend(hs, ls)
    add("結構", 1 if st == "LONG" else -1 if st == "SHORT" else 0, 15)
    prev_hi = hs[-1][1] if hs else None
    prev_lo = ls[-1][1] if ls else None
    brk = 1 if (prev_hi is not None and price > prev_hi) else -1 if (prev_lo is not None and price < prev_lo) else 0
    add("突破前波", brk, 8)
    rs = None
    if market.upper() not in NO_RS and btc_close:
        b_now, b_then = btc_close.get(c.ts), btc_close.get(cs[-21].ts)
        if b_now and b_then:
            diff = (price / cs[-21].close - 1) - (b_now / b_then - 1)
            rs = 50 + _clamp(diff * 100 * 5, -50, 50)   # 相差 1% → RS 差 5
            v = (rs - 50) * 0.3 * sg
            parts["相對 BTC"] = round(v, 2)
            d += v
    vols = [x.volume for x in cs[-21:-1]]
    vr = c.volume / (sum(vols) / len(vols)) if vols and sum(vols) else 0
    candle_dir = 1 if c.close > c.open else -1
    if vr >= 1.5:
        add("放量順向", candle_dir, 4)
    if flow and flow.get("oi_change_24h_pct") is not None and flow.get("price_change_24h_pct") is not None:
        same = (flow["oi_change_24h_pct"] > 0) == (flow["price_change_24h_pct"] * sg > 0)
        parts["持倉量"] = 3 if same else -3
        d += parts["持倉量"]
    d = _clamp(d, 0, 100)
    # 品質分
    q = 0.0
    rng = c.high - c.low
    strong = rng > 0 and ((c.close - c.low) / rng >= 0.7 if sg > 0 else (c.high - c.close) / rng >= 0.7)
    q += 5 if strong else 0
    q += 5 if vr >= 1.0 else 0
    confirm = None
    if h1_after:
        confirm = (h1_after[0].close - price) * sg > 0
        q += 5 if confirm else 0
    total = min(d + q, d + 15)
    caps: list[tuple[int, str]] = []
    if d < 70:
        caps.append((84, "方向分 < 70"))
    if market.upper() not in NO_RS and rs is None:
        caps.append((89, "缺相對 BTC 資料"))
    if confirm is not True:
        caps.append((89, "1H 尚未確認" if confirm is None else "1H 收盤沒有同向"))
    r4 = rsi(closes[-200:], 14)[-1]
    if r4 is not None and (r4 > 75 if sg > 0 else r4 < 25):
        caps.append((84, f"追價：4H RSI {r4:.0f}"))
    if a and abs(price - e20) > 3 * a and (price - e20) * sg > 0:
        caps.append((84, "追價：離 EMA20 超過 3 ATR"))
    if h1_before and len(h1_before) > 30:
        r1 = rsi([x.close for x in h1_before[-200:]], 14)[-1]
        if r1 is not None:
            hot = r1 if sg > 0 else 100 - r1
            if hot > 80:
                caps.append((84, f"追價：1H RSI {r1:.0f}"))
            elif hot >= 70:
                caps.append((92, f"1H RSI {r1:.0f}"))
    if flow and flow.get("funding_rate") is not None:
        f = flow["funding_rate"] * sg
        if f > 0.001:
            caps.append((84, "資金費率同向過熱（> 0.1%）"))
        elif f > 0.0005:
            caps.append((89, "資金費率同向偏熱（> 0.05%）"))
    if flow and flow.get("ls_ratio"):
        lsr = flow["ls_ratio"]
        if (lsr > 2.5 and sg > 0) or (lsr < 0.4 and sg < 0):
            caps.append((89, f"多空比同向擁擠（{lsr:.2f}）"))
    cap = min([x for x, _ in caps], default=100)
    final = round(min(total, cap), 1)
    band = "90+" if final >= 90 else "85–89" if final >= 85 else "<85"
    return {"score": final, "band": band, "direction_score": round(d, 1), "quality": q,
            "caps": [t for x, t in caps if x <= total], "confirm_1h": confirm, "rs": None if rs is None else round(rs),
            "parts": {k: round(v, 1) for k, v in parts.items()}}
