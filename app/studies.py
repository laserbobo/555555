"""R011 吸收的兩個「只作顯示／參考」的指標，以及它們的回測驗證（I-033、I-034）。

兩者都**不影響**通知與模擬下單規則；回測結果有效，再由使用者決定是否納入。

1. 放量不漲（蓄勢，I-033）：用我們已有的 4H 已收盤 K 線。
   量比 = 最近 1 根 4H 成交量 ÷ 前 5 根 4H 平均（＝近 4 小時對前 20 小時），
   量比 ≥ 1.6 且該根漲跌幅 ≤ ±2% → 「放量不漲」。已走出方向（> 2%）的另標「放量上漲／下跌」，只作對照。

2. 爆倉密集帶估算（I-034）：幣安沒有逐倉資料，只能用模型估。我們自己的寫法（概念參考 ru7-one，未複製程式碼）：
   逐小時走過 1H K 線與持倉量（OI）歷史：
   - 先清掉被本根高低點打到爆倉價的估計倉位；
   - OI 比估計存量多 → 差額視為新開倉，依本根主動買入占比拆成多／空，按假設的槓桿分布算爆倉價；
   - OI 比估計存量少 → 全部等比縮小（平倉）。
   最後依爆倉價分組，得到現價下方（多單爆倉）與上方（空單爆倉）的密集帶。槓桿分布是假設，所以只是估計。
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from app.indicators import Candle

# ---------------------------------------------------------------- 放量不漲
VF_BASE = 5          # 前 5 根 4H（20 小時）
VF_MIN_RATIO = 1.6
VF_FLAT = 0.02


def volflat_at(bars: list[Candle], i: int) -> dict | None:
    """第 i 根（已收盤）的放量不漲判定。資料不足回傳 None。"""
    if i < VF_BASE or i >= len(bars):
        return None
    base = [b.volume for b in bars[i - VF_BASE:i]]
    avg = sum(base) / VF_BASE
    c = bars[i]
    if avg <= 0 or c.open <= 0:
        return None
    ratio = c.volume / avg
    chg = c.close / c.open - 1
    state = None
    if ratio >= VF_MIN_RATIO:
        state = "accum" if abs(chg) <= VF_FLAT else ("up" if chg > 0 else "down")
    return {"ratio": round(ratio, 2), "chg": round(chg, 4), "state": state, "bar_ts": c.ts}


VF_LABEL = {"accum": "放量不漲（蓄勢）", "up": "放量上漲", "down": "放量下跌"}


def volflat(bars: list[Candle]) -> dict | None:
    """最新一根已收盤 4H 的判定（給市場卡片顯示）。"""
    if not bars:
        return None
    x = volflat_at(bars, len(bars) - 1)
    if x:
        x["label"] = VF_LABEL.get(x["state"] or "", "")
    return x


def volflat_study(market: str, bars: list[Candle], tf_sec: int = 14400, fwd: int = 6) -> dict:
    """回測：放量不漲之後 24 小時（6 根 4H）的波動，對照全部 K 線的基準。
    只算「新出現」的事件（前一根不是放量不漲）。回傳統計與事件收盤時間（給策略交易分組用）。"""
    ev_abs, ev_rng, ev_up, base_abs, base_rng = [], [], 0, [], []
    accum_close: list[int] = []
    prev_accum = False
    for i in range(VF_BASE, len(bars) - fwd):
        c = bars[i].close
        nxt = bars[i + 1: i + 1 + fwd]
        ret = nxt[-1].close / c - 1
        rng = (max(b.high for b in nxt) - min(b.low for b in nxt)) / c
        base_abs.append(abs(ret))
        base_rng.append(rng)
        x = volflat_at(bars, i)
        is_accum = bool(x and x["state"] == "accum")
        if is_accum:
            accum_close.append(bars[i].ts + tf_sec)
        if is_accum and not prev_accum:
            ev_abs.append(abs(ret))
            ev_rng.append(rng)
            ev_up += ret > 0
        prev_accum = is_accum
    return {"market": market, "n": len(ev_abs), "bars": len(base_abs),
            "ev_abs": ev_abs, "ev_rng": ev_rng, "ev_up": ev_up,
            "base_abs": _mean(base_abs), "base_rng": _mean(base_rng), "base_n": len(base_abs),
            "accum_close": accum_close}


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def volflat_summary(parts: list[dict]) -> dict:
    """合併各市場：事件後 24h 平均漲跌幅（絕對值）、平均高低區間，與基準的倍數；往上的比例。"""
    rows = []
    all_abs, all_rng, all_up = [], [], 0
    b_abs_w = b_rng_w = b_n = 0.0
    for p in parts:
        n = p["n"]
        rows.append({"market": p["market"], "n": n,
                     "abs": _mean(p["ev_abs"]), "rng": _mean(p["ev_rng"]),
                     "base_abs": p["base_abs"], "base_rng": p["base_rng"],
                     "up": p["ev_up"] / n if n else None})
        all_abs += p["ev_abs"]
        all_rng += p["ev_rng"]
        all_up += p["ev_up"]
        if p["base_abs"] is not None:
            b_abs_w += p["base_abs"] * p["base_n"]
            b_rng_w += p["base_rng"] * p["base_n"]
            b_n += p["base_n"]
    n = len(all_abs)
    total = {"market": "合計", "n": n, "abs": _mean(all_abs), "rng": _mean(all_rng),
             "base_abs": b_abs_w / b_n if b_n else None, "base_rng": b_rng_w / b_n if b_n else None,
             "up": all_up / n if n else None}
    for r in rows + [total]:
        r["abs_x"] = round(r["abs"] / r["base_abs"], 2) if r["abs"] and r["base_abs"] else None
        r["rng_x"] = round(r["rng"] / r["base_rng"], 2) if r["rng"] and r["base_rng"] else None
    return {"rows": rows, "total": total}


# ---------------------------------------------------------------- 爆倉密集帶
LEVERAGE = ((3, 0.10), (5, 0.15), (10, 0.30), (20, 0.25), (50, 0.15), (100, 0.05))   # 假設的槓桿分布
MMR = 0.005            # 維持保證金率（近似）
LIQ_BIN = 0.0025       # 爆倉價分格 0.25%
LIQ_WINDOW = 240       # 用最近 240 小時（10 天）的 1H 資料估算
BAND_PCT = 0.01        # 顯示時合併成 1% 一帶
BAND_MAX = 0.15        # 只看現價 ±15%

LOG_BIN = math.log(1 + LIQ_BIN)


def _bin(p: float) -> int:
    return round(math.log(p) / LOG_BIN)


def _price(b: int) -> float:
    return math.exp(b * LOG_BIN)


def estimate(rows: Iterable[tuple]) -> dict[tuple[str, int], float]:
    """rows：時間遞增的 (high, low, close, volume, taker_buy_volume, oi)，oi 與 volume 同單位（幣數）。
    回傳 {(方向 L／S, 爆倉價分格): 估計倉位（幣數）}。"""
    pos: dict[tuple[str, int], float] = {}
    for high, low, close, vol, buy, oi in rows:
        if close <= 0 or low <= 0:
            continue
        lo_b, hi_b = _bin(low), _bin(high)
        for k in [k for k in pos if (k[0] == "L" and k[1] >= lo_b) or (k[0] == "S" and k[1] <= hi_b)]:
            del pos[k]
        if oi is None or oi <= 0:
            continue
        total = sum(pos.values())
        if total > oi:
            f = oi / total
            for k in pos:
                pos[k] *= f
        elif oi > total:
            new = oi - total
            ls = buy / vol if vol > 0 else 0.5
            ls = min(1.0, max(0.0, ls))
            for lev, w in LEVERAGE:
                kl = ("L", _bin(close * (1 - 1 / lev + MMR)))
                ks = ("S", _bin(close * (1 + 1 / lev - MMR)))
                pos[kl] = pos.get(kl, 0.0) + new * ls * w
                pos[ks] = pos.get(ks, 0.0) + new * (1 - ls) * w
    return pos


def bands(pos: dict[tuple[str, int], float], price: float, top: int = 3) -> dict[str, Any]:
    """把估計倉位依「距現價百分比」合併成 1% 一帶。下方＝多單爆倉，上方＝空單爆倉。金額以現價計（USD）。"""
    below: dict[int, float] = {}
    above: dict[int, float] = {}
    for (side, b), size in pos.items():
        p = _price(b)
        d = p / price - 1
        if abs(d) > BAND_MAX or size <= 0:
            continue
        if side == "L" and d < 0:
            k = int(-d // BAND_PCT)
            below[k] = below.get(k, 0.0) + size * price
        elif side == "S" and d > 0:
            k = int(d // BAND_PCT)
            above[k] = above.get(k, 0.0) + size * price

    def fmt(m: dict[int, float], sign: int) -> list[dict]:
        out = []
        for k, usd in sorted(m.items(), key=lambda x: -x[1])[:top]:
            lo, hi = k * BAND_PCT, (k + 1) * BAND_PCT
            p1, p2 = price * (1 + sign * lo), price * (1 + sign * hi)
            out.append({"low": min(p1, p2), "high": max(p1, p2), "mid": (p1 + p2) / 2,
                        "dist": round(sign * (lo + hi) / 2, 4), "usd": usd})
        return out
    return {"price": price, "below": fmt(below, -1), "above": fmt(above, 1),
            "below_usd": sum(below.values()), "above_usd": sum(above.values())}


def align(klines: list[list], oi_hist: list[dict]) -> list[tuple]:
    """幣安原始 1H K 線（含主動買入量）＋ openInterestHist（1h）→ estimate() 的輸入。
    OI 快照時間對齊到 K 線收盤（開盤 + 1 小時）；沒有對應 OI 的小時沿用上一筆。"""
    oi_by_ts = {int(x["timestamp"]) // 1000: float(x["sumOpenInterest"]) for x in oi_hist}
    out, last = [], None
    for k in klines:
        ts = int(k[0]) // 1000
        oi = oi_by_ts.get(ts + 3600, oi_by_ts.get(ts, last))
        last = oi if oi is not None else last
        out.append((float(k[2]), float(k[3]), float(k[4]), float(k[5]), float(k[9]), last))
    return out


def liq_snapshot(klines: list[list], oi_hist: list[dict]) -> dict | None:
    rows = align(klines, oi_hist)[-LIQ_WINDOW:]
    if len(rows) < 48 or rows[-1][5] is None:
        return None
    return bands(estimate(rows), rows[-1][2])


def liq_study(market: str, rows: list[tuple], step: int = 4, fwd: int = 24) -> dict:
    """驗證爆倉密集帶是否有「磁吸」或「反轉」作用（只有約 30 天 OI 歷史，樣本少）。

    每 4 小時取一次樣本：以到當下為止的資料估算，取 1%～8% 範圍內**最大**的一帶（上方或下方）為 M，
    另一側同距離的價位為對照 C。接下來 24 小時：
    - 磁吸：M 先被碰到的比例 vs C 先被碰到的比例（無作用時兩者應接近）；
    - 反轉：碰到後 8 小時內，價格從那個價位往回 ≥ 1% 的比例（M vs C）。"""
    m_first = c_first = none = 0
    m_rev = m_touch = c_rev = c_touch = 0
    for t in range(LIQ_WINDOW, len(rows) - fwd, step):
        win = rows[t - LIQ_WINDOW + 1: t + 1]
        if win[-1][5] is None:
            continue
        price = win[-1][2]
        b = bands(estimate(win), price, top=10)
        cand = [(x["usd"], x["mid"]) for x in b["below"] + b["above"] if 0.01 <= abs(x["dist"]) <= 0.08]
        if not cand:
            continue
        _, m = max(cand)
        c = price * 2 - m          # 另一側同距離
        future = rows[t + 1: t + 1 + fwd]
        hit_m = _first_touch(future, m, price)
        hit_c = _first_touch(future, c, price)
        if hit_m is None and hit_c is None:
            none += 1
        elif hit_c is None or (hit_m is not None and hit_m < hit_c):
            m_first += 1
        elif hit_m is None or hit_c < hit_m:
            c_first += 1
        else:      # 同一根同時碰到兩邊（極少）：不計
            none += 1
        for lvl, hit, is_m in ((m, hit_m, True), (c, hit_c, False)):
            if hit is None:
                continue
            after = future[hit: hit + 8]
            up_side = lvl > price
            rev = any((x[2] <= lvl * 0.99) if up_side else (x[2] >= lvl * 1.01) for x in after)
            if is_m:
                m_touch += 1
                m_rev += rev
            else:
                c_touch += 1
                c_rev += rev
    n = m_first + c_first + none
    return {"market": market, "n": n, "m_first": m_first, "c_first": c_first, "none": none,
            "m_touch": m_touch, "m_rev": m_rev, "c_touch": c_touch, "c_rev": c_rev,
            "hours": len(rows)}


def _first_touch(future: list[tuple], lvl: float, price: float) -> int | None:
    for j, x in enumerate(future):
        if (lvl > price and x[0] >= lvl) or (lvl < price and x[1] <= lvl):
            return j
    return None


def liq_summary(parts: list[dict]) -> dict:
    keys = ("n", "m_first", "c_first", "none", "m_touch", "m_rev", "c_touch", "c_rev", "hours")
    tot = {k: sum(p.get(k, 0) for p in parts) for k in keys}
    tot["market"] = "合計"
    rows = list(parts) + [tot]
    for r in rows:
        n = r["n"]
        r["m_first_pct"] = r["m_first"] / n if n else None
        r["c_first_pct"] = r["c_first"] / n if n else None
        r["m_rev_pct"] = r["m_rev"] / r["m_touch"] if r["m_touch"] else None
        r["c_rev_pct"] = r["c_rev"] / r["c_touch"] if r["c_touch"] else None
    return {"rows": rows[:-1], "total": rows[-1]}
