"""市場狀態（四道門，R002）＋多週期方向（R003）＋品質過濾（R004）。

只描述「現在的狀態」，不產生交易訊號：
門 1 定週期：決策用 4H，日線看環境。
門 2 看趨勢：價格結構（擺動高低點 HH/HL、LH/LL）與 Vegas 排列；兩者衝突 → 有分歧，不選邊。
門 3 關鍵位：由擺動點聚成支撐／阻力區；做多時接近支撐、做空時接近阻力 → 機會靠近。
門 4 找訊號：最近一根 K 線有策略訊號 → 可交易機會。
ADX、CHOP、MACD、日線方向只作品質參考，不單獨決定狀態。
"""
from __future__ import annotations

from app.indicators import Candle, adx, atr, choppiness, ema, macd_hist
from app.strategies import STRATEGY_NAMES

SWING = 3


def swings(candles: list[Candle], n: int = SWING) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """已確認的擺動高點與低點（左右各 n 根）。"""
    highs, lows = [], []
    for i in range(n, len(candles) - n):
        w = candles[i - n: i + n + 1]
        if candles[i].high == max(c.high for c in w):
            highs.append((i, candles[i].high))
        if candles[i].low == min(c.low for c in w):
            lows.append((i, candles[i].low))
    return highs, lows


def structure_trend(highs, lows) -> str | None:
    if len(highs) < 2 or len(lows) < 2:
        return None
    hh, hl = highs[-1][1] > highs[-2][1], lows[-1][1] > lows[-2][1]
    if hh and hl:
        return "LONG"
    if not hh and not hl:
        return "SHORT"
    return None


def vegas_regime(closes: list[float]) -> str | None:
    vals = [ema(closes, p)[-1] for p in (12, 144, 169, 576, 676)]
    if any(v is None for v in vals):
        return None
    f, t1, t2, b1, b2 = vals  # type: ignore[misc]
    if min(t1, t2) > max(b1, b2) and f > max(t1, t2):
        return "LONG"
    if max(t1, t2) < min(b1, b2) and f < min(t1, t2):
        return "SHORT"
    return None


def zones(points: list[float], atr_v: float) -> list[dict]:
    """把接近的擺動點聚成區間（相距 0.6 ATR 以內），回傳 [{low, high, touches}]。"""
    out: list[dict] = []
    for p in sorted(points):
        if out and p - out[-1]["high"] <= 0.6 * atr_v:
            out[-1]["high"] = p
            out[-1]["touches"] += 1
        else:
            out.append({"low": p, "high": p, "touches": 1})
    for z in out:
        z["low"] -= 0.25 * atr_v
        z["high"] += 0.25 * atr_v
    return out


def daily_bias(candles4h: list[Candle]) -> str | None:
    """由 4H 組成已收盤日線，EMA20/EMA50 與收盤位置判斷日線方向。"""
    days: dict[int, float] = {}
    for c in candles4h:
        days[c.ts // 86400] = c.close  # 每日最後一根 4H 的收盤
    keys = sorted(days)
    if candles4h and (candles4h[-1].ts + 14400) % 86400 != 0:
        keys = keys[:-1]  # 今天尚未收盤
    closes = [days[k] for k in keys]
    e20, e50 = ema(closes, 20)[-1] if closes else None, ema(closes, 50)[-1] if closes else None
    if e20 is None or e50 is None:
        return None
    if e20 > e50 and closes[-1] > e50:
        return "LONG"
    if e20 < e50 and closes[-1] < e50:
        return "SHORT"
    return None


WORD = {"LONG": "偏多", "SHORT": "偏空", None: "不明"}


def market_state(candles: list[Candle], recent_signals: list[dict], tf_sec: int = 14400) -> dict:
    if len(candles) < 200:
        return {"status": "資料不足", "doors": [], "quality": {}}
    closes = [c.close for c in candles]
    a = atr(candles, 14)[-1] or 0.0
    price = closes[-1]
    window = candles[-180:]
    highs, lows = swings(window)
    st = structure_trend(highs, lows)
    vg = vegas_regime(closes)
    doors = [{"name": "門 1 定週期", "ok": True, "text": "決策週期 4 小時；日線看環境"}]

    dirs = {d for d in (st, vg) if d}
    conflict = len(dirs) == 2
    direction = None if conflict or not dirs else dirs.pop()
    t2 = f"價格結構{WORD[st]}（{'高點、低點墊高' if st == 'LONG' else '高點、低點降低' if st == 'SHORT' else '高低點不一致'}）；Vegas 排列{WORD[vg]}"
    doors.append({"name": "門 2 看趨勢", "ok": direction is not None,
                  "text": t2 + ("→ 兩者衝突，有分歧" if conflict else "")})

    sup = [z for z in zones([p for _, p in lows], a) if z["high"] < price + 0.5 * a]
    res = [z for z in zones([p for _, p in highs], a) if z["low"] > price - 0.5 * a]
    near_sup = max(sup, key=lambda z: z["high"]) if sup else None
    near_res = min(res, key=lambda z: z["low"]) if res else None
    in_zone = False
    if direction == "LONG" and near_sup:
        in_zone = price - near_sup["high"] <= 0.5 * a
    elif direction == "SHORT" and near_res:
        in_zone = near_res["low"] - price <= 0.5 * a
    key = near_sup if direction == "LONG" else near_res if direction == "SHORT" else None
    doors.append({"name": "門 3 關鍵位", "ok": in_zone,
                  "text": ("價格已進入" if in_zone else "價格尚未到")
                  + (f"{'支撐' if direction == 'LONG' else '阻力'}區 {key['low']:.6g}～{key['high']:.6g}" if key else "關鍵區（無可用區間）")})

    last_bar = candles[-1].ts
    trig = [s for s in recent_signals if s["bar_ts"] >= last_bar - tf_sec and
            (direction is None or s["direction"] == direction)]
    doors.append({"name": "門 4 找訊號", "ok": bool(trig),
                  "text": ("最近一根 K 線出現：" + "、".join(sorted({STRATEGY_NAMES.get(s['strategy'], s['strategy']) for s in trig}))) if trig else "尚無進場訊號"})

    if conflict:
        status = "有分歧"
    elif direction is None:
        status = "等"
    elif trig:
        status = "可交易機會"
    elif in_zone:
        status = "機會靠近"
    else:
        status = "等"

    adx_v = adx(candles, 14)[-1]
    chop = choppiness(candles, 14)[-1]
    h = macd_hist(closes)[-1]
    bias = daily_bias(candles)
    quality = {
        "daily_bias": WORD[bias],
        "against_daily": bool(direction and bias and direction != bias),
        "adx": round(adx_v, 1) if adx_v is not None else None,
        "chop": round(chop, 1) if chop is not None else None,
        "macd_hist": "多方" if h and h > 0 else "空方" if h and h < 0 else "—",
    }
    return {"status": status, "direction": direction, "direction_text": WORD[direction],
            "doors": doors, "quality": quality, "price": price, "atr": a,
            "support": near_sup, "resistance": near_res}
