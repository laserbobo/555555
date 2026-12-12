"""R012（Fiapp 圖表模型概念，自行設計）：只作顯示與回測研究，不影響通知與模擬單。

- I-037 概率波動錐＋目標價概率：用「過去」LOOKBACK 根 4H 的經驗分布，推未來 HORIZON 根的價格區間，
  以及某價位在 HORIZON 根內被碰到的機率。只用訊號當下以前的資料（不偷看未來）。
- I-038 行情狀態：ADX、震盪指數、EMA50 斜率、ATR 百分位 → 趨勢多／趨勢空／震盪／高波動／過渡。
- I-039 假突破／真突破（含掃損）：收盤突破前 N 根高低點，K 根內收回＝假突破；影線刺穿但收回＝掃損。
- I-040 日線共振：由 4H 組成已收盤日線，EMA20／EMA50 判斷日線方向（與市場狀態面板同一規則）。

Fiapp 閉源，以上規則全是我們自己定義的，不是 Fiapp 的演算法。
"""
from __future__ import annotations

import bisect
import math
from datetime import datetime, timezone

from app.indicators import Candle, adx, atr, choppiness, ema

TF4 = 14400
LOOKBACK = 540       # 約 90 天 4H
HORIZON = 6          # 未來 6 根 4H＝24 小時
CONE_Q = (0.025, 0.16, 0.5, 0.84, 0.975)   # 95%／68% 區間與中位數


# ---------------- I-037 概率波動錐 ----------------
def _excursions(c: list[Candle], h: int = HORIZON):
    """每根 k：未來 h 根的收盤對數報酬、最大上漲、最大下跌（對數）。最後 h 根沒有完整未來 → None。"""
    n = len(c)
    ret, up, dn = [None] * n, [None] * n, [None] * n
    for k in range(n - h):
        base = c[k].close
        if base <= 0:
            continue
        hi = max(x.high for x in c[k + 1: k + 1 + h])
        lo = min(x.low for x in c[k + 1: k + 1 + h])
        ret[k] = math.log(c[k + h].close / base)
        up[k] = math.log(hi / base)
        dn[k] = math.log(base / lo) if lo > 0 else None
    return ret, up, dn


def _quant(sorted_xs: list[float], q: float) -> float:
    if not sorted_xs:
        return float("nan")
    pos = q * (len(sorted_xs) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_xs) - 1)
    return sorted_xs[lo] + (sorted_xs[hi] - sorted_xs[lo]) * (pos - lo)


def _past(series: list, i: int, h: int = HORIZON, lookback: int = LOOKBACK) -> list[float]:
    """在第 i 根收盤時「已經知道結果」的樣本：k + h ≤ i。"""
    end = i - h + 1
    return [x for x in series[max(0, end - lookback): max(0, end)] if x is not None]


def cone_at(c: list[Candle], i: int, ex=None, h: int = HORIZON) -> dict | None:
    """第 i 根收盤時的波動錐：未來 h 根收盤價的 2.5／16／50／84／97.5 分位價。"""
    ret = (ex or _excursions(c, h))[0]
    xs = sorted(_past(ret, i, h))
    if len(xs) < 100:
        return None
    p = c[i].close
    qs = [p * math.exp(_quant(xs, q)) for q in CONE_Q]
    return {"h": h, "hours": h * 4, "p2": qs[0], "p16": qs[1], "p50": qs[2], "p84": qs[3], "p97": qs[4], "n": len(xs)}


def touch_odds(ex, i: int, direction: str, target_pct: float, kind: str) -> float | None:
    """第 i 根收盤後 HORIZON 根內，價格碰到「順向 target_pct%」（kind=tp）或「逆向 target_pct%」（kind=sl）的歷史機率。"""
    _, up, dn = ex
    favorable_up = direction == "LONG"
    use_up = favorable_up if kind == "tp" else not favorable_up
    xs = _past(up if use_up else dn, i)
    if len(xs) < 100 or target_pct is None:
        return None
    d = math.log(1 + target_pct / 100) if use_up else -math.log(1 - min(target_pct, 99) / 100)
    return sum(1 for x in xs if x >= d) / len(xs)


def cone_calibration(market: str, c: list[Candle], step: int = HORIZON) -> dict:
    """錐準不準：實際 24h 後收盤落在 68%／95% 區間的比例（應接近 68%／95%）；也比較區間寬度。"""
    ex = _excursions(c)
    n = in68 = in95 = 0
    w68 = []
    for i in range(LOOKBACK + HORIZON, len(c) - HORIZON, step):
        cn = cone_at(c, i, ex)
        if not cn:
            continue
        fut = c[i + HORIZON].close
        n += 1
        in68 += cn["p16"] <= fut <= cn["p84"]
        in95 += cn["p2"] <= fut <= cn["p97"]
        w68.append((cn["p84"] - cn["p16"]) / c[i].close)
    return {"market": market, "n": n, "in68": in68, "in95": in95,
            "cov68": round(in68 / n, 4) if n else None, "cov95": round(in95 / n, 4) if n else None,
            "width68": round(sum(w68) / len(w68), 5) if w68 else None}


def calib_total(rows: list[dict]) -> dict:
    n = sum(r["n"] for r in rows)
    a = sum(r["in68"] for r in rows)
    b = sum(r["in95"] for r in rows)
    return {"market": "合計", "n": n, "in68": a, "in95": b,
            "cov68": round(a / n, 4) if n else None, "cov95": round(b / n, 4) if n else None, "width68": None}


def odds_bucket(p: float | None) -> str:
    if p is None:
        return "無資料"
    return "低（<30%）" if p < 0.30 else "中（30–60%）" if p < 0.60 else "高（≥60%）"


# ---------------- I-038 行情狀態 ----------------
REGIMES = ("趨勢多", "趨勢空", "震盪", "高波動", "過渡")


def regime_series(c: list[Candle]) -> list[str | None]:
    """每根 4H 收盤時的行情狀態（只用當下以前的資料）。
    高波動：ATR/價 在過去 540 根的 90 百分位以上；
    趨勢：ADX ≥ 25 且震盪指數 < 50，方向看收盤與 EMA50、EMA50 近 10 根斜率；
    震盪：ADX < 20 或震盪指數 > 61.8；其餘＝過渡。參數固定，沒有依資料調整。"""
    n = len(c)
    ad, ch, at = adx(c, 14), choppiness(c, 14), atr(c, 14)
    e50 = ema([x.close for x in c], 50)
    natr = [(at[i] / c[i].close) if at[i] and c[i].close else None for i in range(n)]
    out: list[str | None] = [None] * n
    for i in range(n):
        a, cp, e, nv = ad[i], ch[i], e50[i], natr[i]
        if None in (a, cp, e, nv) or i < 200 or e50[i - 10] is None:
            continue
        past = sorted(x for x in natr[max(0, i - LOOKBACK): i] if x is not None)
        if len(past) >= 100 and nv >= _quant(past, 0.9):
            out[i] = "高波動"
        elif a >= 25 and cp < 50:
            slope = e - e50[i - 10]
            if c[i].close > e and slope > 0:
                out[i] = "趨勢多"
            elif c[i].close < e and slope < 0:
                out[i] = "趨勢空"
            else:
                out[i] = "過渡"
        elif a < 20 or cp > 61.8:
            out[i] = "震盪"
        else:
            out[i] = "過渡"
    return out


def regime_now(c: list[Candle]) -> str | None:
    return regime_series(c[-800:])[-1] if len(c) >= 220 else None


# ---------------- I-040 日線共振 ----------------
def daily_bias_series(c: list[Candle]):
    """回傳 (各日線收盤時間, 各日線收盤後的方向)。日線＝UTC 一天（6 根 4H），只用已收盤日。"""
    days: dict[int, float] = {}
    for x in c:
        days[x.ts // 86400] = x.close
    keys = sorted(days)
    closes = [days[k] for k in keys]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    ends, bias = [], []
    for j, k in enumerate(keys):
        b = None
        if e20[j] is not None and e50[j] is not None:
            if e20[j] > e50[j] and closes[j] > e50[j]:
                b = "LONG"
            elif e20[j] < e50[j] and closes[j] < e50[j]:
                b = "SHORT"
        ends.append((k + 1) * 86400)
        bias.append(b)
    return ends, bias


def bias_at(series, ts: int) -> str | None:
    """在時間 ts 已收盤的最後一根日線的方向。"""
    ends, bias = series
    j = bisect.bisect_right(ends, ts) - 1
    return bias[j] if j >= 0 else None


# ---------------- I-039 假突破／真突破／掃損 ----------------
BO_N = 20         # 突破「前 20 根 4H」的最高／最低
BO_BUF = 0.1      # 至少超過 0.1 ATR 才算突破
BO_K = 3          # 3 根內收盤回到突破位以內＝假突破
BO_HOLD = 6       # 進場後持有 6 根（24 小時）
VOL_BIG = 1.5     # 突破那根成交量 ≥ 前 20 根平均 1.5 倍＝放量


def breakout_events(c: list[Candle]) -> list[dict]:
    """事件：收盤突破（close 超出前 N 根高低 + 緩衝）與掃損（影線超出、收盤收回）。同方向 N 根內只算第一個。"""
    at = atr(c, 14)
    out = []
    last = {"up": -10**9, "down": -10**9}
    for i in range(BO_N + 15, len(c) - BO_K - BO_HOLD - 1):
        a = at[i]
        if not a:
            continue
        win = c[i - BO_N: i]
        hi = max(x.high for x in win)
        lo = min(x.low for x in win)
        vavg = sum(x.volume for x in win) / BO_N
        big = vavg > 0 and c[i].volume >= VOL_BIG * vavg
        for side, lvl in (("up", hi), ("down", lo)):
            if i - last[side] < BO_N:
                continue
            sgn = 1 if side == "up" else -1
            beyond_close = sgn * (c[i].close - lvl) >= BO_BUF * a
            beyond_wick = sgn * ((c[i].high if side == "up" else c[i].low) - lvl) >= BO_BUF * a
            if beyond_close:
                fake = any(sgn * (c[i + j].close - lvl) <= 0 for j in range(1, BO_K + 1))
                out.append({"i": i, "type": "breakout", "side": side, "level": lvl, "fake": fake, "big_vol": big})
                last[side] = i
            elif beyond_wick and sgn * (c[i].close - lvl) < 0:
                out.append({"i": i, "type": "sweep", "side": side, "level": lvl, "big_vol": big})
                last[side] = i
    return out


def _ret(c: list[Candle], i_in: int, i_out: int, sgn: int, cost: float) -> float:
    """以 i_in 收盤進、i_out 收盤出；sgn=+1 做多、-1 做空；扣來回成本（占倉位報酬率）。"""
    return sgn * (c[i_out].close / c[i_in].close - 1) - cost


def fakeout_study(market: str, c: list[Candle], cost: float) -> dict:
    """三種做法的 24 小時報酬（扣手續費＋滑價，未含資金費率）：
    A 突破收盤立刻追、B 等 3 根仍站穩才進（避開假突破，但進得晚）、C 掃損後反向做。"""
    ev = breakout_events(c)
    bo = [e for e in ev if e["type"] == "breakout"]
    sw = [e for e in ev if e["type"] == "sweep"]
    A, B, C = [], [], []
    fake_big = [e["fake"] for e in bo if e["big_vol"]]
    fake_small = [e["fake"] for e in bo if not e["big_vol"]]
    for e in bo:
        s = 1 if e["side"] == "up" else -1
        A.append(_ret(c, e["i"], e["i"] + BO_HOLD, s, cost))
        if not e["fake"]:
            j = e["i"] + BO_K
            B.append(_ret(c, j, j + BO_HOLD, s, cost))
    for e in sw:
        s = -1 if e["side"] == "up" else 1   # 往上掃完收回 → 做空
        C.append(_ret(c, e["i"], e["i"] + BO_HOLD, s, cost))
    return {"market": market, "breakouts": len(bo), "fakes": sum(1 for e in bo if e["fake"]),
            "fake_big": [sum(fake_big), len(fake_big)], "fake_small": [sum(fake_small), len(fake_small)],
            "sweeps": len(sw), "A": A, "B": B, "C": C}


def _stat(xs: list[float]) -> dict:
    n = len(xs)
    if not n:
        return {"n": 0, "win_rate": None, "avg": None, "total": 0.0, "se": None}
    m = sum(xs) / n
    se = (sum((x - m) ** 2 for x in xs) / (n - 1) / n) ** 0.5 if n > 1 else None
    return {"n": n, "win_rate": round(sum(1 for x in xs if x > 0) / n, 4), "avg": m, "total": sum(xs),
            "se": se}


def fakeout_summary(parts: list[dict]) -> dict:
    rows = []
    for p in parts + [{"market": "合計", **{k: [x for q in parts for x in q[k]] for k in ("A", "B", "C")},
                                         "breakouts": sum(q["breakouts"] for q in parts),
                                         "fakes": sum(q["fakes"] for q in parts),
                                         "fake_big": [sum(q["fake_big"][0] for q in parts), sum(q["fake_big"][1] for q in parts)],
                                         "fake_small": [sum(q["fake_small"][0] for q in parts), sum(q["fake_small"][1] for q in parts)],
                                         "sweeps": sum(q["sweeps"] for q in parts)}]:
        rows.append({"market": p["market"], "breakouts": p["breakouts"],
                     "fake_rate": round(p["fakes"] / p["breakouts"], 4) if p["breakouts"] else None,
                     "fake_rate_big": round(p["fake_big"][0] / p["fake_big"][1], 4) if p["fake_big"][1] else None,
                     "fake_rate_small": round(p["fake_small"][0] / p["fake_small"][1], 4) if p["fake_small"][1] else None,
                     "sweeps": p["sweeps"], "A": _stat(p["A"]), "B": _stat(p["B"]), "C": _stat(p["C"])})
    return {"rows": rows, "params": {"n": BO_N, "buf_atr": BO_BUF, "k": BO_K, "hold": BO_HOLD, "vol_big": VOL_BIG}}


def breakout_now(c: list[Candle]) -> dict | None:
    """最近 BO_N 根內最新一次突破／掃損與目前狀態（顯示用；尚未滿 3 根的標「待確認」）。"""
    if len(c) < BO_N + 20:
        return None
    seg = c[-(BO_N * 3):]
    # breakout_events 需要後面留 K+HOLD 根；即時版自己判斷最後幾根
    at = atr(seg, 14)
    best = None
    for i in range(BO_N + 15, len(seg)):
        a = at[i]
        if not a:
            continue
        win = seg[i - BO_N: i]
        hi, lo = max(x.high for x in win), min(x.low for x in win)
        for side, lvl in (("up", hi), ("down", lo)):
            sgn = 1 if side == "up" else -1
            if sgn * (seg[i].close - lvl) >= BO_BUF * a:
                after = seg[i + 1: i + 1 + BO_K]
                fake = any(sgn * (x.close - lvl) <= 0 for x in after)
                status = "假突破" if fake else ("真突破" if len(after) >= BO_K else "待確認")
                best = {"side": side, "level": lvl, "status": status, "bars_ago": len(seg) - 1 - i, "kind": "突破"}
            elif sgn * ((seg[i].high if side == "up" else seg[i].low) - lvl) >= BO_BUF * a:
                best = {"side": side, "level": lvl, "status": "掃損", "bars_ago": len(seg) - 1 - i, "kind": "掃損"}
    if best and best["bars_ago"] <= BO_N:
        return best
    return None


# ---------------- 交易標註與分組 ----------------
def annotate(market: str, c: list[Candle], trades: list[dict]) -> None:
    """把 4H 交易標上：進場時的行情狀態、日線方向是否同向、TP1／SL 在 24h 內被碰到的歷史機率。就地修改。"""
    if not trades or not c:
        return
    idx = {x.ts + TF4: i for i, x in enumerate(c)}
    ex = _excursions(c)
    reg = regime_series(c)
    dser = daily_bias_series(c)
    for t in trades:
        i = idx.get(t["bar_close_ts"])
        if i is None:
            continue
        r = reg[i]
        b = bias_at(dser, t["bar_close_ts"])
        t["r012"] = {
            "regime": r,
            "with_trend": (r == "趨勢多" and t["direction"] == "LONG") or (r == "趨勢空" and t["direction"] == "SHORT"),
            "daily": "無方向" if b is None else ("同向" if b == t["direction"] else "逆向"),
            "tp1_odds": touch_odds(ex, i, t["direction"], t.get("tp1_pct"), "tp"),
            "sl_odds": touch_odds(ex, i, t["direction"], t.get("risk_pct"), "sl"),
        }


def year_of(ts: int) -> int:
    return datetime.fromtimestamp(ts + 8 * 3600, timezone.utc).year


# ---------------- 回測報告 ----------------
def _rets(ts: list[dict]) -> list[float]:
    from app.metrics import as_ret
    return [as_ret(t)["net_r"] for t in ts if t.get("net_r") is not None]


def _vs(g: list[float], rest: list[float]) -> str:
    """這組與其餘交易的平均差：兩組都 ≥ 30 筆且差距 > 2 個標準誤才算明顯。"""
    a, b = _stat(g), _stat(rest)
    if a["n"] < 30 or b["n"] < 30 or a["se"] is None or b["se"] is None:
        return "樣本不足"
    d = a["avg"] - b["avg"]
    se = (a["se"] ** 2 + b["se"] ** 2) ** 0.5
    if se > 0 and d > 2 * se:
        return "明顯較好"
    if se > 0 and d < -2 * se:
        return "明顯較差"
    return "差異不明顯"


def _split(ts: list[dict], key, order: list[str]) -> list[dict]:
    out = []
    for g in order:
        mine = [t for t in ts if key(t) == g]
        if not mine:
            continue
        rest = [t for t in ts if key(t) != g]
        s = _stat(_rets(mine))
        s.pop("se", None)
        out.append({"group": g, **s, "vs_rest": _vs(_rets(mine), _rets(rest))})
    return out


def _r(t: dict) -> dict:
    return t.get("r012") or {}


def splits(ts: list[dict]) -> dict:
    trend = [t for t in ts if _r(t).get("regime") in ("趨勢多", "趨勢空")]
    return {
        "all": {k: v for k, v in _stat(_rets(ts)).items() if k != "se"},
        "regime": _split(ts, lambda t: _r(t).get("regime") or "無資料", list(REGIMES) + ["無資料"]),
        "trend_dir": _split(trend, lambda t: "順著趨勢" if _r(t).get("with_trend") else "逆著趨勢", ["順著趨勢", "逆著趨勢"]),
        "daily": _split(ts, lambda t: _r(t).get("daily") or "無資料", ["同向", "逆向", "無方向", "無資料"]),
        "tp1_odds": _split(ts, lambda t: odds_bucket(_r(t).get("tp1_odds")), ["低（<30%）", "中（30–60%）", "高（≥60%）", "無資料"]),
        "sl_odds": _split(ts, lambda t: odds_bucket(_r(t).get("sl_odds")), ["低（<30%）", "中（30–60%）", "高（≥60%）", "無資料"]),
    }


def yearly(ts: list[dict]) -> list[dict]:
    years = sorted({year_of(t["bar_close_ts"]) for t in ts})
    out = []
    for y in years:
        g = [t for t in ts if year_of(t["bar_close_ts"]) == y]
        s = _stat(_rets(g))
        s.pop("se", None)
        out.append({"year": y, **s, "markets": sorted({t["market"] for t in g})})
    return out


def report(pooled: dict, strategies: list[tuple[str, str]], names: dict, calib: list[dict], fo_parts: list[dict],
           data: list[dict]) -> dict:
    rows = []
    allts = []
    for st, tf in strategies:
        ts = [t for t in pooled.get((st, tf), []) if t.get("net_r") is not None]
        if not ts:
            continue
        allts += ts
        rows.append({"strategy": st, "strategy_name": names[st], "tf": tf, **splits(ts), "yearly": yearly(ts)})
    if allts:
        rows.append({"strategy": "all", "strategy_name": "四策略合計", "tf": "4h", **splits(allts), "yearly": yearly(allts)})
    return {"strategies": rows,
            "cone": {"rows": calib + ([calib_total(calib)] if calib else []), "lookback": LOOKBACK, "horizon": HORIZON},
            "fakeout": fakeout_summary(fo_parts) if fo_parts else None,
            "history": [d for d in data if d["tf"] == "4h"]}


# ---------------- 候選過濾規則對照（2026-12-12 使用者看完 R012 回測後要求）----------------
# 只用進場當下已知的資料：行情狀態＝訊號 K 線收盤時（含）以前算出；日線方向＝訊號 K 線收盤時已收盤的最後一根日線。
FILTERS = {
    "base": "現行（不過濾）",
    "no_daily_against": "跳過日線逆向",
    "no_high_vol": "跳過高波動",
    "both": "兩者都跳過",
}
SPLIT_YEAR = 2024   # 前段 2020–2023、後段 2024–2026


def filter_signals(c: list[Candle], sigs: list) -> dict[str, list]:
    """把同一批訊號依四種規則過濾（每種規則再各自模擬，空出的持倉位可以讓後面的訊號進場，與即時相同）。"""
    reg = regime_series(c)
    dser = daily_bias_series(c)
    out = {k: [] for k in FILTERS}
    for s in sigs:
        i = s.bar_index
        if i >= len(c):
            continue
        against = bias_at(dser, c[i].ts + TF4) not in (None, s.direction)
        hv = reg[i] == "高波動"
        out["base"].append(s)
        if not against:
            out["no_daily_against"].append(s)
        if not hv:
            out["no_high_vol"].append(s)
        if not against and not hv:
            out["both"].append(s)
    return out


def _dd_ret(rs_by_exit: list[tuple[int, float]]) -> float:
    cum = peak = dd = 0.0
    for _, r in sorted(rs_by_exit):
        cum += r
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    return dd


def _fstat(ts: list[dict]) -> dict:
    from app.metrics import as_ret
    rs = [(t.get("exit_ts") or t["bar_close_ts"], as_ret(t)["net_r"]) for t in ts if t.get("net_r") is not None]
    n = len(rs)
    tot = sum(r for _, r in rs)
    return {"n": n, "win_rate": round(sum(1 for _, r in rs if r > 0) / n, 4) if n else None,
            "avg": tot / n if n else None, "total": tot, "max_dd": _dd_ret(rs)}


def filter_compare(runs: dict, strategies: list[str], names: dict) -> list[dict]:
    """runs: {(策略, 規則): [交易…]}（各市場合併）→ 每個策略＋四策略合計：各規則全期、前段、後段、逐年。"""
    out = []
    for st in list(strategies) + ["all"]:
        rows = []
        for fk, label in FILTERS.items():
            ts = [t for s in (strategies if st == "all" else [st]) for t in runs.get((s, fk), [])]
            early = [t for t in ts if year_of(t["bar_close_ts"]) < SPLIT_YEAR]
            late = [t for t in ts if year_of(t["bar_close_ts"]) >= SPLIT_YEAR]
            years = {}
            for t in ts:
                years.setdefault(year_of(t["bar_close_ts"]), []).append(t)
            rows.append({"filter": fk, "label": label, "all": _fstat(ts), "early": _fstat(early), "late": _fstat(late),
                         "years": {str(y): {k: v for k, v in _fstat(g).items() if k in ("n", "total")}
                                   for y, g in sorted(years.items())}})
        if rows[0]["all"]["n"]:
            out.append({"strategy": st, "strategy_name": "四策略合計" if st == "all" else names[st], "rows": rows})
    return out


def live_rule_filters(trades: list[dict], gate: int | None, name: str) -> dict | None:
    """超級趨勢「現行上線規則」（1H 收盤確認＋1H 收盤後分數 ≥ 門檻，進場價＝1H 收盤）再疊過濾。
    與「評分與 1H 確認對照」同一口徑：從主回測的訊號取符合上線規則的單（不重新排持倉位）。
    日線方向、行情狀態都是 4H 訊號收盤當下已知的（比 1H 確認還早一小時）。"""
    if not gate:
        return None
    live = []
    for t in trades:
        cf = t.get("confirm") or {}
        if cf.get("skip") or cf.get("net_r") is None or cf.get("score") is None or cf["score"] < gate:
            continue
        live.append({"bar_close_ts": t["bar_close_ts"], "exit_ts": cf.get("exit_ts") or t.get("exit_ts"),
                     "net_r": cf["net_r"], "risk_pct": cf["risk_pct"], "r012": t.get("r012") or {}})
    keep = {
        "base": lambda t: True,
        "no_daily_against": lambda t: t["r012"].get("daily") != "逆向",
        "no_high_vol": lambda t: t["r012"].get("regime") != "高波動",
        "both": lambda t: t["r012"].get("daily") != "逆向" and t["r012"].get("regime") != "高波動",
    }
    runs = {("st", fk): [t for t in live if f(t)] for fk, f in keep.items()}
    out = filter_compare(runs, ["st"], {"st": name})
    if not out:
        return {"gate": gate, "rows": []}
    rows = out[0]["rows"]
    rows[0]["label"] = f"現行上線規則（1H 確認＋分數≥{gate}）"
    for r in rows[1:]:
        r["label"] = "上線規則＋" + r["label"]
    return {"gate": gate, "strategy_name": name, "rows": rows}
