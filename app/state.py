"""市場狀態（四道門，R002）＋多週期方向（R003）＋品質過濾（R004）。

只描述「現在的狀態」，不產生交易訊號：
門 1 定週期：決策用 4H，日線看環境。
門 2 看趨勢：價格結構（擺動高低點 HH/HL、LH/LL）與 Vegas 排列；兩者衝突 → 有分歧，不選邊。
門 3 關鍵位：由擺動點聚成支撐／阻力區；做多時接近支撐、做空時接近阻力 → 機會靠近。
門 4 找訊號：最近一根 K 線有策略訊號 → 可交易機會。
ADX、CHOP、MACD、日線方向只作品質參考，不單獨決定狀態。
"""
from __future__ import annotations

import math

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


def _round_level(price: float, up: bool) -> float:
    step = 5 * 10 ** (math.floor(math.log10(price)) - 1) if price > 0 else 1
    return (math.floor(price / step) + 1) * step if up else math.floor(price / step) * step


def level_zones(candles: list[Candle], a: float) -> list[dict]:
    """支撐／壓力區：4H 擺動點（近 180 根）＋ 日線擺動點（近 250 天，右側 2 天確認）＋ 資料期間最高／最低，
    相近的點聚成區間並記錄來源；價格上方（或下方）完全沒有區間時，補上最近的整數關卡。"""
    if len(candles) < 30 or a <= 0:
        return []
    from app.models import daily_from_4h, pivots
    pts: list[tuple[float, str]] = []
    highs, lows = swings(candles[-180:])
    pts += [(p, "4H 擺動高點") for _, p in highs] + [(p, "4H 擺動低點") for _, p in lows]
    daily = [d for end, d in daily_from_4h(candles) if end <= candles[-1].ts + 14400][-250:]
    dh, dl = pivots(daily, 2)
    pts += [(v, "日線擺動高點") for _, _, v in dh] + [(v, "日線擺動低點") for _, _, v in dl]
    pts += [(max(c.high for c in candles), "資料期間最高"), (min(c.low for c in candles), "資料期間最低")]
    out: list[dict] = []
    for p, src in sorted(pts):
        if out and p - out[-1]["high"] <= 0.6 * a and p - out[-1]["low"] <= 1.5 * a:  # 區間最寬 1.5 ATR
            out[-1]["high"] = p
            out[-1]["touches"] += 1
            out[-1]["sources"].add(src)
        else:
            out.append({"low": p, "high": p, "touches": 1, "sources": {src}})
    for z in out:
        z["low"] -= 0.25 * a
        z["high"] += 0.25 * a
        z["sources"] = sorted(z["sources"])
    price = candles[-1].close
    if not any(z["low"] > price - 0.5 * a for z in out):
        r = _round_level(price, True)
        out.append({"low": r - 0.25 * a, "high": r + 0.25 * a, "touches": 0, "sources": ["整數關卡（上方無歷史區間）"]})
    if not any(z["high"] < price + 0.5 * a for z in out):
        r = _round_level(price, False)
        out.append({"low": r - 0.25 * a, "high": r + 0.25 * a, "touches": 0, "sources": ["整數關卡（下方無歷史區間）"]})
    return sorted(out, key=lambda z: z["low"])


def nearest_levels(candles: list[Candle], a: float) -> dict:
    """最近的支撐、壓力與距離（以 ATR 計）。"""
    price = candles[-1].close
    zs = level_zones(candles, a)
    sup = [z for z in zs if z["high"] < price + 0.5 * a]
    res = [z for z in zs if z["low"] > price - 0.5 * a]
    ns = max(sup, key=lambda z: z["high"]) if sup else None
    nr = min(res, key=lambda z: z["low"]) if res else None
    if ns:
        ns = {**ns, "dist_atr": round(max(0.0, price - ns["high"]) / a, 2)}
    if nr:
        nr = {**nr, "dist_atr": round(max(0.0, nr["low"] - price) / a, 2)}
    for z in zs:
        z["dist_atr"] = round((z["low"] - price) / a if z["low"] > price else (z["high"] - price) / a if z["high"] < price else 0.0, 2)
    return {"zones": zs, "support": ns, "resistance": nr}


def _zone_check(candles: list[Candle], a: float, direction: str | None):
    lv = nearest_levels(candles, a)
    ns, nr = lv["support"], lv["resistance"]
    in_zone = False
    if direction == "LONG" and ns:
        in_zone = ns["dist_atr"] <= 0.5
    elif direction == "SHORT" and nr:
        in_zone = nr["dist_atr"] <= 0.5
    return in_zone, ns, nr, lv["zones"]


def _zstr(z: dict) -> str:
    return f"{z['low']:.6g}～{z['high']:.6g}"


# 以關鍵位本身為進場條件的模型：位置由模型自己保證
KEY_LEVEL_MODELS = {"model_a", "model_b", "model_c", "model_d", "model_e", "model_f"}  # D 頸線、F 整理區也是關鍵位


def location_check(candles: list[Candle], direction: str, strategy: str) -> tuple[bool, str]:
    """訊號發布當下的「門 3 關鍵位」：做多要靠近支撐區、做空要靠近阻力區（0.5 ATR 內）。"""
    if strategy in KEY_LEVEL_MODELS:
        return True, "模型本身就是在關鍵位進場"
    if len(candles) < 200:
        return False, "資料不足，無法判斷位置"
    a = atr(candles[-400:], 14)[-1] or 0.0
    ok, sup, res, _ = _zone_check(candles[-1500:], a, direction)
    z = sup if direction == "LONG" else res
    word = "支撐" if direction == "LONG" else "壓力"
    if z is None:
        return False, "沒有偵測到區間（資料不足）"
    if ok:
        return True, f"位於{word}區 {_zstr(z)} 附近（距 {z['dist_atr']} ATR）"
    return False, f"位置不佳：最近的{word}區 {_zstr(z)}，距離 {z['dist_atr']} ATR"


def trend_check(candles: list[Candle]) -> str | None:
    """「門 2 看趨勢」：結構與 Vegas 一致（或只有一個有方向）時的方向；衝突或都沒方向 → None。"""
    highs, lows = swings(candles[-180:])
    st = structure_trend(highs, lows)
    vg = vegas_regime([c.close for c in candles[-1400:]])
    dirs = {d for d in (st, vg) if d}
    return dirs.pop() if len(dirs) == 1 else None


def grade_signal(candles: list[Candle], direction: str, strategy: str) -> dict:
    """訊號分級（門 4 = 訊號本身）：A＝門 2 方向一致且門 3 在關鍵位；B＝其中一個不符；C＝兩個都不符。"""
    trend = trend_check(candles)
    trend_ok = trend == direction
    loc_ok, loc_text = location_check(candles, direction, strategy)
    grade = "A" if trend_ok and loc_ok else "C" if not trend_ok and not loc_ok else "B"
    t_text = f"趨勢{'一致' if trend_ok else '不一致'}（門 2：{WORD[trend] if trend else '無明確方向'}）"
    return {"grade": grade, "trend_ok": trend_ok, "location_ok": loc_ok,
            "location": loc_text, "trend": t_text}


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

    in_zone, near_sup, near_res, all_zones = _zone_check(candles, a, direction)

    def zdesc(z, word):
        return f"{word} {_zstr(z)}（距 {z['dist_atr']} ATR）" if z else f"{word}：無"
    if not all_zones:
        t3 = "沒有偵測到區間（資料不足）"
    elif direction is None:
        if near_sup is not None and near_res is not None and near_sup["low"] == near_res["low"]:
            t3 = f"方向未定，不判斷位置；價格位於區間 {_zstr(near_sup)} 內"
        else:
            t3 = "方向未定，不判斷位置；" + zdesc(near_sup, "最近支撐") + "、" + zdesc(near_res, "最近壓力")
    else:
        key = near_sup if direction == "LONG" else near_res
        word = "支撐" if direction == "LONG" else "壓力"
        if key is None:
            t3 = f"沒有偵測到{word}區（資料不足）"
        elif in_zone:
            t3 = f"價格在{word}區 {_zstr(key)} 內或附近（距 {key['dist_atr']} ATR）"
        else:
            t3 = f"已偵測到{word}區 {_zstr(key)}，價格不在區間內，距離 {key['dist_atr']} ATR"
    doors.append({"name": "門 3 關鍵位", "ok": in_zone, "text": t3})

    last_bar = candles[-1].ts
    trig = [s for s in recent_signals if s["bar_ts"] >= last_bar - tf_sec and
            (direction is None or s["direction"] == direction)]
    doors.append({"name": "門 4 找訊號", "ok": bool(trig),
                  "text": ("最近一根 K 線出現：" + "、".join(sorted({STRATEGY_NAMES.get(s['strategy'], s['strategy']) for s in trig}))) if trig else "尚無進場訊號"})

    # 標題必須反映四道門實際結果：只有四道門全過才叫「可交易機會」
    dword = WORD[direction] if direction else ""
    if conflict:
        status, headline = "有分歧", "有分歧，觀望（結構與 Vegas 方向衝突）"
    elif direction is None:
        status, headline = "無明確方向", "無明確方向，觀望"
    elif in_zone and trig:
        status, headline = "可交易機會", f"可交易機會・{dword}（四道門全過）"
    elif trig:
        status, headline = "位置不佳", f"方向{dword}・有訊號但未在關鍵位（位置不佳）"
    elif in_zone:
        status, headline = "機會靠近", f"方向{dword}・已到關鍵位，等進場訊號"
    else:
        status, headline = "等待進場位", f"方向{dword}・等待進場位（未到關鍵位）"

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
    return {"status": status, "headline": headline, "direction": direction, "direction_text": WORD[direction],
            "doors": doors, "quality": quality, "price": price, "atr": a,
            "support": near_sup, "resistance": near_res, "zones": all_zones}
