"""R014（Blackpipi 交易系統）交易分級回測：只回測＋顯示，不影響現行通知與模擬單（使用者 2026-12-13）。

原系統把每筆交易依「趨勢、位置、入場」三項對齊多少分成 A+／A／B／C。原文的入場確認靠 1 分鐘訂單流
（大單吸收、反向大單進攻、Delta／CVD 效率轉換），我們沒有逐筆資料，改用 4H／1H K 線與主動買入量做替代，
三項定義如下（全部只用進場當下已收盤的資料，參數固定、沒有針對結果調整）：

趨勢（順大）：1H EMA20 在 EMA50 同側（做多在上），且最後一個已收盤的日線收盤在日線 EMA50 同側。
位置（共振）：最近 3 根 4H（含訊號 K）測試過的價位 ±0.5 個 4H ATR 內，下列四類理由至少兩類：
    ① 4H 水平位：較早的 4H 擺動低點（做多）或被突破的擺動高點（角色互換）
    ② 1H 水平位：較早的 1H 擺動低點或被突破的擺動高點
    ③ 均線：4H EMA50 或日線 EMA20
    ④ 斐波那契：最近一段 4H 波段的 0.5～0.618 回撤區
    （做空全部反過來。）
入場（確認）：兩項都要有
    ① 反向進攻＝最後一根已收盤 1H 收盤越過前 3 根 1H 的最高（做空：跌破最低）
    ② 效率轉換＝近 4 根 1H 主動買賣差順向、且前 4 根是逆向（有人打、打不動，換對手打得動）；
       資料源沒有主動買入量時，改用 4H 訊號 K 的反向影線 ≥ 全長 40%（吸收的價格痕跡）
分級：三項都有＝A+、兩項＝A、一項＝B、零項＝C。另外單獨記錄「前方空間」：進場到反方向最近的 4H 擺動點
距離 ÷ 止損距離 ≥ 2R（原文 A+ 要求 2R 空間）。
"""
from __future__ import annotations

import bisect

from app.indicators import Candle, atr, ema

H1 = 3600
H4 = 14400
D1 = 86400

PIVOT = 3            # 擺動點：左右各 3 根
LEVEL_LOOKBACK = 120  # 4H 水平位往回看 120 根（20 天）；1H 用 4 倍根數
TEST_BARS = 3        # 最近 3 根 4H 的最低（最高）＝本次測試的位置
NEAR_ATR = 0.5       # 理由要在測試位置 ±0.5 個 4H ATR 內
LOC_MIN = 2          # 至少兩類理由＝位置共振
WICK_SHARE = 0.4     # 沒有主動買入量時：反向影線 ≥ K 線全長 40%
ROOM_R = 2.0         # 前方空間 ≥ 2R

GRADES = ("A+", "A", "B", "C")
ITEMS = {"trend": "趨勢同向（1H＋日線）", "loc": "位置共振（≥2 類理由）", "confirm": "入場確認（反向進攻＋效率轉換）",
         "room": "前方空間 ≥2R"}


def pivots(c: list[Candle], k: int = PIVOT) -> tuple[list[int], list[int]]:
    """擺動高點、低點的索引（第 i 根要等到 i+k 根收盤才確認）。"""
    hi, lo = [], []
    for i in range(k, len(c) - k):
        h, l_ = c[i].high, c[i].low
        if all(h > c[j].high for j in range(i - k, i)) and all(h >= c[j].high for j in range(i + 1, i + k + 1)):
            hi.append(i)
        if all(l_ < c[j].low for j in range(i - k, i)) and all(l_ <= c[j].low for j in range(i + 1, i + k + 1)):
            lo.append(i)
    return hi, lo


def daily(c4: list[Candle]) -> list[Candle]:
    """4H 合成日線（UTC 日）。"""
    out: list[Candle] = []
    cur: list[Candle] = []
    for c in c4:
        if cur and c.ts // D1 != cur[0].ts // D1:
            out.append(_merge(cur))
            cur = []
        cur.append(c)
    if cur:
        out.append(_merge(cur))
    return out


def _merge(cs: list[Candle]) -> Candle:
    return Candle(cs[0].ts - cs[0].ts % D1, cs[0].open, max(x.high for x in cs), min(x.low for x in cs),
                  cs[-1].close, sum(x.volume for x in cs))


class Ctx:
    """單一市場的指標快取。"""

    def __init__(self, c4: list[Candle], h1: list[Candle]):
        self.c4, self.h1 = c4, h1
        self.a4 = atr(c4, 14)
        self.e4_50 = ema([c.close for c in c4], 50)
        self.p4h, self.p4l = pivots(c4)
        self.p1h, self.p1l = pivots(h1)
        cl1 = [c.close for c in h1]
        self.e1_20, self.e1_50 = ema(cl1, 20), ema(cl1, 50)
        self.d = daily(c4)
        self.d_ts = [x.ts for x in self.d]
        dcl = [x.close for x in self.d]
        self.ed20, self.ed50 = ema(dcl, 20), ema(dcl, 50)
        self.taker = any(getattr(c, "taker_buy", None) is not None for c in h1[-500:])

    def _day(self, ts: int) -> int:
        """ts 當下最後一根已收盤日線的索引（-1＝沒有）。"""
        return bisect.bisect_right(self.d_ts, ts - D1) - 1


def _levels(idx: list[int], c: list[Candle], lo_i: int, hi_i: int, field: str) -> list[float]:
    """索引在 [lo_i, hi_i) 的擺動點價格。"""
    a = bisect.bisect_left(idx, lo_i)
    b = bisect.bisect_left(idx, hi_i)
    return [getattr(c[i], field) for i in idx[a:b]]


def classify(t: dict, x: Ctx) -> dict | None:
    bi, k, sg = t["bar_index"], t["h1_known"], 1 if t["direction"] == "LONG" else -1
    entry, stop = t["entry"], t["stop"]
    c4, h1 = x.c4, x.h1
    a = x.a4[bi]
    if not a or k < 60 or bi < LEVEL_LOOKBACK:
        return None
    # ---- 趨勢 ----
    e20, e50 = x.e1_20[k - 1], x.e1_50[k - 1]
    t1h = e20 is not None and e50 is not None and (e20 - e50) * sg > 0
    di = x._day(c4[bi].ts + H4)
    tday = di >= 0 and x.ed50[di] is not None and (x.d[di].close - x.ed50[di]) * sg > 0
    trend = t1h and tday
    # ---- 位置 ----
    win = c4[bi - TEST_BARS + 1: bi + 1]
    test = min(c.low for c in win) if sg > 0 else max(c.high for c in win)
    near = NEAR_ATR * a

    def hit(levels: list[float]) -> bool:
        return any(abs(L - test) <= near and (entry - L) * sg >= -near for L in levels)

    old4 = bi - TEST_BARS + 1 - PIVOT   # 擺動點要在測試之前就已確認
    lo4 = bi - LEVEL_LOOKBACK
    sup4 = _levels(x.p4l if sg > 0 else x.p4h, c4, lo4, old4, "low" if sg > 0 else "high")
    flip4 = [L for L in _levels(x.p4h if sg > 0 else x.p4l, c4, lo4, old4, "high" if sg > 0 else "low")
             if (entry - L) * sg > 0]
    r_h4 = hit(sup4 + flip4)
    # 1H：測試開始（最早那根 4H 開盤）之前已確認的擺動點
    k_test = bisect.bisect_left([c.ts for c in h1[max(0, k - 400): k]], win[0].ts) + max(0, k - 400)
    old1, lo1 = k_test - PIVOT, k - LEVEL_LOOKBACK * 4
    sup1 = _levels(x.p1l if sg > 0 else x.p1h, h1, lo1, old1, "low" if sg > 0 else "high")
    flip1 = [L for L in _levels(x.p1h if sg > 0 else x.p1l, h1, lo1, old1, "high" if sg > 0 else "low")
             if (entry - L) * sg > 0]
    r_h1 = hit(sup1 + flip1)
    mas = [v for v in (x.e4_50[bi], x.ed20[di] if di >= 0 else None) if v is not None]
    r_ma = hit(mas)
    r_fib = False
    # 最近一段 4H 波段（做多：擺動低點 → 其後的擺動高點），都在測試之前確認
    ps_lo = _levels(x.p4l, c4, lo4, old4, "ts")
    ps_hi = _levels(x.p4h, c4, lo4, old4, "ts")
    if ps_lo and ps_hi:
        il = bisect.bisect_left(x.p4l, lo4)
        ih = bisect.bisect_left(x.p4h, lo4)
        lows = [i for i in x.p4l[il:] if i < old4]
        highs = [i for i in x.p4h[ih:] if i < old4]
        if sg > 0:
            hh = highs[-1]
            ll = [i for i in lows if i < hh]
            if ll:
                L, H = c4[ll[-1]].low, c4[hh].high
                z1, z2 = H - 0.618 * (H - L), H - 0.5 * (H - L)
                r_fib = z1 - near <= test <= z2 + near
        else:
            ll = lows[-1]
            hh = [i for i in highs if i < ll]
            if hh:
                H, L = c4[hh[-1]].high, c4[ll].low
                z1, z2 = L + 0.5 * (H - L), L + 0.618 * (H - L)
                r_fib = z1 - near <= test <= z2 + near
    reasons = [n for n, ok in (("h4", r_h4), ("h1", r_h1), ("ma", r_ma), ("fib", r_fib)) if ok]
    loc = len(reasons) >= LOC_MIN
    # ---- 入場確認 ----
    last = h1[k - 1]
    prev = h1[k - 4: k - 1]
    disp = bool(prev) and ((last.close - max(c.high for c in prev)) if sg > 0 else (min(c.low for c in prev) - last.close)) > 0
    if x.taker and k >= 8 and all(c.taker_buy is not None for c in h1[k - 8: k]):
        def delta(cs):
            return sum(2 * c.taker_buy - c.volume for c in cs)
        eff = delta(h1[k - 4: k]) * sg > 0 and delta(h1[k - 8: k - 4]) * sg < 0
        eff_src = "taker"
    else:
        s4 = c4[bi]
        rng = s4.high - s4.low
        wick = (min(s4.open, s4.close) - s4.low) if sg > 0 else (s4.high - max(s4.open, s4.close))
        eff = rng > 0 and wick / rng >= WICK_SHARE
        eff_src = "wick"
    confirm = disp and eff
    # ---- 前方空間 ----
    risk = abs(entry - stop)
    opp = _levels(x.p4h if sg > 0 else x.p4l, c4, lo4, bi - PIVOT + 1, "high" if sg > 0 else "low")
    ahead = [(L - entry) * sg for L in opp if (L - entry) * sg > 0]
    room = (min(ahead) / risk) if ahead and risk > 0 else None   # None＝前方 20 天內沒有擺動點擋路
    room_ok = room is None or room >= ROOM_R
    n = int(trend) + int(loc) + int(confirm)
    return {"trend": trend, "t1h": t1h, "tday": tday, "loc": loc, "reasons": reasons,
            "confirm": confirm, "disp": disp, "eff": eff, "eff_src": eff_src,
            "room": room_ok, "room_r": room, "n": n, "grade": GRADES[3 - n]}


def tag(trades: list[dict], c4: list[Candle], h1: list[Candle]) -> None:
    """在 R013 的現行實際規則交易上加 r014 分級（就地）。"""
    if not trades or not c4 or not h1:
        return
    x = Ctx(c4, h1)
    for t in trades:
        if "bar_index" not in t:
            continue
        try:
            t["r014"] = classify(t, x)
        except (IndexError, TypeError, ValueError):
            t["r014"] = None


# ---- 彙整 ----
def _dd(rows: list[tuple[int, float]]) -> float:
    cum = peak = dd = 0.0
    for _, r in sorted(rows):
        cum += r
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    return dd


def _stats(ts: list[dict], mid: int) -> dict:
    n = len(ts)
    rets = [t["net_r"] * t["risk_pct"] / 100 for t in ts]
    rs = [t["net_r"] for t in ts]
    first = [r for t, r in zip(ts, rets) if t["entry_ts"] < mid]
    second = [r for t, r in zip(ts, rets) if t["entry_ts"] >= mid]
    return {"n": n, "win_rate": round(sum(1 for r in rets if r > 0) / n, 4) if n else None,
            "avg_r": sum(rs) / n if n else None, "avg": sum(rets) / n if n else None, "total": sum(rets),
            "max_dd": _dd([(t["exit_ts"], r) for t, r in zip(ts, rets)]),
            "h1_n": len(first), "h1_total": sum(first), "h1_avg": sum(first) / len(first) if first else None,
            "h2_n": len(second), "h2_total": sum(second), "h2_avg": sum(second) / len(second) if second else None}


MIN_N = 30


def separates(hi: dict, lo: dict) -> bool:
    """高分組（A+＋A）每筆平均在全期、前半、後半都高於低分組（B＋C），而且兩組各有 ≥30 筆。"""
    if hi["n"] < MIN_N or lo["n"] < MIN_N:
        return False
    pairs = (("avg", "avg"), ("h1_avg", "h1_avg"), ("h2_avg", "h2_avg"))
    return all(hi[a] is not None and lo[b] is not None and hi[a] > lo[b] for a, b in pairs)


def report(trades: list[dict], names: dict) -> dict:
    ts_all = [t for t in trades if t.get("r014")]
    if not ts_all:
        return {"rows": []}
    lo = min(t["entry_ts"] for t in ts_all)
    hi = max(t["entry_ts"] for t in ts_all)
    mid = lo + (hi - lo) // 2
    out = []
    keys = list(names) + sorted({t["strategy"] for t in ts_all} - set(names))
    for st in keys + ["all"]:
        ts = ts_all if st == "all" else [t for t in ts_all if t["strategy"] == st]
        if not ts:
            continue
        grades = [{"key": g, **_stats([t for t in ts if t["r014"]["grade"] == g], mid)} for g in GRADES]
        hi_g = _stats([t for t in ts if t["r014"]["n"] >= 2], mid)
        lo_g = _stats([t for t in ts if t["r014"]["n"] <= 1], mid)
        items = []
        for ik, il in ITEMS.items():
            items.append({"key": ik, "label": il, "yes": _stats([t for t in ts if t["r014"][ik]], mid),
                          "no": _stats([t for t in ts if not t["r014"][ik]], mid)})
        out.append({"strategy": st, "strategy_name": "四策略合計" if st == "all" else names.get(st, st),
                    "base": _stats(ts, mid), "grades": grades, "high": hi_g, "low": lo_g,
                    "separates": separates(hi_g, lo_g), "items": items})
    return {"rows": out, "mid": mid, "from": lo, "to": hi, "min_n": MIN_N,
            "eff_src": sorted({t["r014"]["eff_src"] for t in ts_all}),
            "markets": sorted({t["market"] for t in ts_all})}
