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
import os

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


VEGAS_MIN_BARS = 1000  # EMA676 以 SMA 起算，至少約 1.5 倍週期的資料才當作可靠；不足就不判斷 Vegas


def vegas_regime(closes: list[float]) -> str | None:
    if len(closes) < VEGAS_MIN_BARS:
        return None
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
    """依價格尺度取整數關卡：級距＝價格最高位數的 1/10（23,298 → 1,000；27.2 → 1；0.0071 → 0.0001）。"""
    if price <= 0:
        return 0.0
    e = math.floor(math.log10(price)) - 1
    step = 10.0 ** e
    n = math.floor(price / step + 1e-9)
    return round(((n + 1) if up else n) * step, max(0, -e))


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
    if not any(z["high"] >= price for z in out):
        r = _round_level(price, True)
        out.append({"low": r - 0.25 * a, "high": r + 0.25 * a, "touches": 0, "sources": ["整數關卡（上方無歷史區間）"]})
    if not any(z["low"] <= price for z in out):
        r = _round_level(price, False)
        out.append({"low": r - 0.25 * a, "high": r + 0.25 * a, "touches": 0, "sources": ["整數關卡（下方無歷史區間）"]})
    return sorted(out, key=lambda z: z["low"])


def nearest_levels(candles: list[Candle], a: float) -> dict:
    """最近的支撐、壓力與距離（以 ATR 計）。"""
    price = candles[-1].close
    zs = level_zones(candles, a)
    # 距離從區的邊緣量起；價格已跌破整個區（在區的下緣之下）就不算支撐，改當壓力（做空鏡像）
    sup = [z for z in zs if z["low"] <= price]
    res = [z for z in zs if z["high"] >= price]
    ns = max(sup, key=lambda z: z["high"]) if sup else None
    nr = min(res, key=lambda z: z["low"]) if res else None
    if ns:
        ns = {**ns, "dist_atr": round(max(0.0, price - ns["high"]) / a, 2)}
    if nr:
        nr = {**nr, "dist_atr": round(max(0.0, nr["low"] - price) / a, 2)}
    for z in zs:
        z["dist_atr"] = round((z["low"] - price) / a if z["low"] > price else (z["high"] - price) / a if z["high"] < price else 0.0, 2)
    return {"zones": zs, "support": ns, "resistance": nr}


# 即時引擎採用哪一版分級。v0.4.15–17 v2 只做影子試算；v0.4.18 使用者看過上線前驗證後切到 v2（兩級：通知／不通知）。
# 設 GATES_LIVE=v1 可退回舊規則。另一版仍會試算並存進訊號參數，方便對照。
LIVE_GATES = os.environ.get("GATES_LIVE", "v2").strip().lower()   # 2026-12-09 使用者看過新舊對照後切到 v2
NOTIFY_GRADES = ("A", "B1", "B2")   # 只分兩級：這三級「通知」並可開模擬單；C、空間不足「不通知」

# 門 3 到位距離（從區的邊緣量起）依區的來源分級：含日線擺動點的區 1 ATR，其他 0.5 ATR（gates-v2）
ZONE_TOL_4H = 0.5
ZONE_TOL_DAILY = 1.0


def zone_tol(z: dict | None, gates: str | None = None) -> float:
    if (gates or LIVE_GATES) != "v2" or not z:
        return ZONE_TOL_4H
    return ZONE_TOL_DAILY if any("日線" in s for s in z.get("sources", [])) else ZONE_TOL_4H


def _zone_check(candles: list[Candle], a: float, direction: str | None):
    lv = nearest_levels(candles, a)
    ns, nr = lv["support"], lv["resistance"]
    in_zone = False
    if direction == "LONG" and ns:
        in_zone = ns["dist_atr"] <= zone_tol(ns)
    elif direction == "SHORT" and nr:
        in_zone = nr["dist_atr"] <= zone_tol(nr)
    return in_zone, ns, nr, lv["zones"]


def _zstr(z: dict) -> str:
    return f"{z['low']:.6g}～{z['high']:.6g}"


# 突破型模型（D 頸線、F 整理區）：不再自動算到位，要「已收盤站到被突破位置外側，且離它不超過 1 ATR」
BREAKOUT_MODELS = {"model_d", "model_f"}
BREAKOUT_MAX_ATR = 1.0


def _location(candles: list[Candle], direction: str, strategy: str,
              break_level: float | None = None, gates: str = "v2") -> tuple[bool, str, bool]:
    """回傳（到位, 說明, 是否只靠日線區 1 ATR 放寬才到位）。"""
    if len(candles) < 200:
        return False, "資料不足，無法判斷位置", False
    a = atr(candles[-400:], 14)[-1] or 0.0
    if strategy in BREAKOUT_MODELS and break_level is not None and a > 0:
        close = candles[-1].close
        beyond = close > break_level if direction == "LONG" else close < break_level
        dist = abs(close - break_level) / a
        if beyond and dist <= BREAKOUT_MAX_ATR:
            return True, f"突破位置 {break_level:.6g} 外側 {dist:.2f} ATR（≤ {BREAKOUT_MAX_ATR} ATR）", False
        if not beyond:
            return False, f"位置不佳：收盤沒有站到突破位置 {break_level:.6g} 外側", False
        return False, f"位置不佳：已離突破位置 {break_level:.6g} {dist:.2f} ATR（> {BREAKOUT_MAX_ATR} ATR，追價）", False
    lv = nearest_levels(candles[-1500:], a)
    z = lv["support"] if direction == "LONG" else lv["resistance"]
    word = "支撐" if direction == "LONG" else "壓力"
    if z is None:
        return False, "沒有偵測到區間（資料不足）", False
    tol = zone_tol(z, gates)
    ok = z["dist_atr"] <= tol
    wide = ok and z["dist_atr"] > ZONE_TOL_4H
    if ok:
        return True, f"位於{word}區 {_zstr(z)} 附近（距 {z['dist_atr']} ATR，容許 {tol} ATR）", wide
    return False, f"位置不佳：最近的{word}區 {_zstr(z)}，距離 {z['dist_atr']} ATR（容許 {tol} ATR）", False


def location_check(candles: list[Candle], direction: str, strategy: str,
                   break_level: float | None = None) -> tuple[bool, str]:
    """訊號發布當下的「門 3 關鍵位」（gates-v2 規則）：做多靠近支撐區、做空靠近壓力區，從區的邊緣量起。"""
    ok, text, _ = _location(candles, direction, strategy, break_level, "v2")
    return ok, text


# ---- 改前規則（gates-v1，2026-12-09 以前的即時分級），保留做上線前對照 ----
KEY_LEVEL_MODELS_V1 = {"model_a", "model_b", "model_c", "model_d", "model_e", "model_f"}


def location_check_v1(candles: list[Candle], direction: str, strategy: str) -> tuple[bool, str]:
    """舊門 3：關鍵位模型自動算到位；其他策略 0.5 ATR 內（舊的支撐／壓力挑法）。"""
    if strategy in KEY_LEVEL_MODELS_V1:
        return True, "模型本身就是在關鍵位進場"
    if len(candles) < 200:
        return False, "資料不足，無法判斷位置"
    cs = candles[-1500:]
    a = atr(candles[-400:], 14)[-1] or 0.0
    if a <= 0:
        return False, "資料不足，無法判斷位置"
    price = cs[-1].close
    zs = level_zones(cs, a)
    word = "支撐" if direction == "LONG" else "壓力"
    if direction == "LONG":
        c = [z for z in zs if z["high"] < price + 0.5 * a]
        z = max(c, key=lambda z: z["high"]) if c else None
        d = round(max(0.0, price - z["high"]) / a, 2) if z else None
    else:
        c = [z for z in zs if z["low"] > price - 0.5 * a]
        z = min(c, key=lambda z: z["low"]) if c else None
        d = round(max(0.0, z["low"] - price) / a, 2) if z else None
    if z is None:
        return False, "沒有偵測到區間（資料不足）"
    if d <= 0.5:
        return True, f"位於{word}區 {_zstr(z)} 附近（距 {d} ATR）"
    return False, f"位置不佳：最近的{word}區 {_zstr(z)}，距離 {d} ATR"


def grade_signal_v1(candles: list[Candle], direction: str, strategy: str) -> dict:
    """舊分級：A＝門 2 方向一致且門 3 在關鍵位；B＝其中一個不符；C＝兩個都不符。"""
    highs, lows = swings(candles[-180:])
    st = structure_trend(highs, lows)
    vg = vegas_regime([c.close for c in candles[-1400:]])
    dirs = {d for d in (st, vg) if d}
    trend = dirs.pop() if len(dirs) == 1 else None
    trend_ok = trend == direction
    loc_ok, loc_text = location_check_v1(candles, direction, strategy)
    grade = "A" if trend_ok and loc_ok else "C" if not trend_ok and not loc_ok else "B"
    t_text = f"趨勢{'一致' if trend_ok else '不一致'}（門 2：{WORD[trend] if trend else '無明確方向'}）"
    return {"grade": grade, "trend_ok": trend_ok, "location_ok": loc_ok,
            "location": loc_text, "trend": t_text, "gates_version": "gates-v1"}


GATES_VERSION = "gates-v2"   # 2026-12-09 使用者採用外部修訂提案（日線降級、轉折初期、日線區 1 ATR、第 5 門、A/B1/B2/C）
MAX_STOP_PCT = 10.0          # 第 5 門：止損距離上限（% of price）
MIN_RR_FAR = 1.5             # 第 5 門：最遠目標報酬風險比（移動出場的策略不設最遠目標，視為通過）


def turning_early(candles: list[Candle], st: str | None) -> str | None:
    """轉折初期：結構有方向、日線同向、價格已站上（跌破）EMA144／169 兩條線。回傳方向或 None。"""
    if st is None:
        return None
    closes = [c.close for c in candles[-1400:]]
    e144, e169 = ema(closes, 144)[-1], ema(closes, 169)[-1]
    if e144 is None or e169 is None:
        return None
    price = closes[-1]
    above = price > max(e144, e169) if st == "LONG" else price < min(e144, e169)
    return st if above and daily_bias(candles) == st else None


def trend_state(candles: list[Candle]) -> tuple[str | None, str]:
    """門 2：回傳（方向, 狀態）。狀態：一致／單一／轉折初期／有分歧／無明確方向。"""
    highs, lows = swings(candles[-180:])
    st = structure_trend(highs, lows)
    vg = vegas_regime([c.close for c in candles[-1400:]])
    dirs = {d for d in (st, vg) if d}
    if st and not vg and turning_early(candles, st):
        # 結構已轉向、Vegas 還沒排好（沒方向）、日線同向、價格已站上／跌破 EMA144／169 → 轉折初期（最高 B2）
        # v0.4.17 修正：原本只在「結構與 Vegas 相反」時檢查，條件互相矛盾，實際永遠 0 筆
        return st, "轉折初期"
    if len(dirs) == 1:
        return next(iter(dirs)), "一致"
    te = turning_early(candles, st)
    if te:
        return te, "轉折初期"
    if len(dirs) == 2:
        return None, "有分歧"
    return None, "無明確方向"


def trend_check(candles: list[Candle]) -> str | None:
    """「門 2 看趨勢」：結構與 Vegas 一致（或只有一個有方向）時的方向；衝突或都沒方向 → None。"""
    d, s = trend_state(candles)
    return d if s == "一致" else None


def space_check(candles: list[Candle], direction: str, sig) -> tuple[bool, str]:
    """第 5 門（空間與風險）：TP1 ≥ 1R；最遠目標 ≥ 1.5R（移動出場不設最遠目標，略過）；
    前方最近反向關鍵區的邊緣至少 1R 遠；止損距離 ≤ MAX_STOP_PCT%。"""
    if sig is None:
        return True, "（沒有訊號價位，略過）"
    entry, stop = sig.entry, sig.stop
    risk = abs(entry - stop)
    if risk <= 0:
        return False, "止損距離為 0"
    tp1 = sig.tp1
    far = sig.tp3 or sig.tp2 or sig.tp1
    r1 = abs(tp1 - entry) / risk
    rf = abs(far - entry) / risk
    stop_pct = risk / entry * 100
    fails = []
    if r1 < 0.999:
        fails.append(f"TP1 只有 {r1:.2f}R（< 1R）")
    if sig.exit_plan != "half_tp1_trail" and rf < MIN_RR_FAR:
        fails.append(f"最遠目標 {rf:.2f}R（< {MIN_RR_FAR}R）")
    if stop_pct > MAX_STOP_PCT:
        fails.append(f"止損距離 {stop_pct:.1f}%（> {MAX_STOP_PCT}%）")
    a = atr(candles[-400:], 14)[-1] or 0.0
    if a > 0:
        lv = nearest_levels(candles[-1500:], a)
        z = lv["resistance"] if direction == "LONG" else lv["support"]
        if z is not None:
            edge = z["low"] if direction == "LONG" else z["high"]
            room = (edge - entry) if direction == "LONG" else (entry - edge)
            if 0 <= room < risk:
                fails.append(f"前方{'壓力' if direction == 'LONG' else '支撐'}區 {_zstr(z)} 只有 {room / risk:.2f}R 空間（< 1R）")
    if fails:
        return False, "空間不足：" + "；".join(fails)
    return True, f"空間足夠（TP1 {r1:.1f}R、最遠 {rf:.1f}R、止損 {stop_pct:.1f}%）"


def grade_signal_v2(candles: list[Candle], direction: str, strategy: str,
                    break_level: float | None = None, sig=None) -> dict:
    """訊號分級（gates-v2）：
    第 5 門不過 → 「空間不足」（不給級別）。
    A ＝趨勢一致＋門 3 到位＋日線不逆向；B1＝順勢但未到位（觀察清單）；B2＝到位但逆勢（含轉折初期）；C＝其他。
    門 2 無明確方向／有分歧 → 最高 C；轉折初期 → 最高 B2；日線逆向 → 降一級（A→B2、B1/B2→C）。"""
    tdir, tstate = trend_state(candles)
    trend_ok = tdir == direction and tstate == "一致"
    turning = tdir == direction and tstate == "轉折初期"
    loc_ok, loc_text, loc_wide = _location(candles, direction, strategy, break_level, "v2")
    bias = daily_bias(candles)
    daily_against = bias is not None and bias != direction
    space_ok, space_text = space_check(candles, direction, sig)
    if not space_ok:
        grade = "空間不足"
    else:
        if trend_ok and loc_ok:
            grade = "A"
        elif trend_ok:
            grade = "B1"
        elif loc_ok and tdir is not None:
            grade = "B2"   # 到位但逆勢，或轉折初期
        else:
            grade = "C"
        if tdir is None and grade != "C":
            grade = "C"
        if turning and grade == "A":
            grade = "B2"
        if daily_against:
            grade = {"A": "B2", "B1": "C", "B2": "C"}.get(grade, grade)
    state_word = {"一致": WORD[tdir] if tdir else "", "轉折初期": f"轉折初期・{WORD[tdir]}" if tdir else ""}.get(tstate, tstate)
    t_text = f"趨勢{'一致' if trend_ok else '不一致'}（門 2：{state_word or '無明確方向'}）"
    return {"grade": grade, "trend_ok": trend_ok, "location_ok": loc_ok, "space_ok": space_ok,
            "daily_against": daily_against, "turning": turning, "loc_wide": loc_wide,
            "location": loc_text, "trend": t_text, "space": space_text,
            "daily": f"日線{WORD[bias]}" + ("（逆向，降一級）" if daily_against else ""),
            "gates_version": GATES_VERSION}


def grade_signal(candles: list[Candle], direction: str, strategy: str,
                 break_level: float | None = None, sig=None, gates: str | None = None) -> dict:
    """即時用的分級：依 LIVE_GATES 回傳 v1 或 v2 的結果；另一版的級別一併附上（grade_v1／grade_v2）供對照。"""
    v1 = grade_signal_v1(candles, direction, strategy)
    v2 = grade_signal_v2(candles, direction, strategy, break_level, sig)
    live = v2 if (gates or LIVE_GATES) == "v2" else v1
    shadow = v1 if live is v2 else v2
    return {**live, "grade_v1": v1["grade"], "grade_v2": v2["grade"],
            "v2_turning": v2["turning"], "v2_loc_wide": v2["loc_wide"],
            "shadow": {k: shadow.get(k) for k in ("grade", "trend", "location", "space", "daily", "gates_version") if shadow.get(k) is not None}}


def grade_in(grade: str | None, allowed) -> bool:
    """設定裡的 "B" 同時代表 v2 的 B1、B2（沿用舊設定值）。"""
    if grade is None:
        return False
    return grade in allowed or (grade in ("B1", "B2") and "B" in allowed)


def notify_level(grade: str | None) -> str:
    """兩級：A／B1／B2（與舊規則的 A／B）＝通知；C、空間不足＝不通知。"""
    return "通知" if grade in NOTIFY_GRADES or grade in ("B",) else "不通知"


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
    try:  # R012（I-037～I-039）：只顯示，不影響四道門、通知與模擬單
        from app import r012
        seg = candles[-(r012.LOOKBACK + r012.HORIZON + 60):]
        quality["regime"] = r012.regime_now(candles)
        cn = r012.cone_at(seg, len(seg) - 1)
        quality["cone"] = {k: round(v, 6) for k, v in cn.items()} if cn else None
        quality["breakout"] = r012.breakout_now(candles)
    except Exception:  # noqa: BLE001
        pass
    return {"status": status, "headline": headline, "direction": direction, "direction_text": WORD[direction],
            "doors": doors, "quality": quality, "price": price, "atr": a,
            "support": near_sup, "resistance": near_res, "zones": all_zones}
