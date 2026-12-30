"""績效統計：以 R（風險倍數）為單位，同時列出樣本數。"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))


def summarise(signals: list[dict]) -> dict:
    """signals：已依出場時間無關的任意順序；只統計 status=CLOSED 的。
    R 取到小數 6 位（v0.4.58）：網頁把 R × 每筆倉位換成 U，取 3 位會差到幾 U（SOL +677.88 U 曾顯示成 +675.00 U）。"""
    closed = sorted([s for s in signals if s["status"] == "CLOSED" and s["net_r"] is not None],
                    key=lambda s: s["exit_ts"])
    open_n = sum(1 for s in signals if s["status"] == "OPEN")
    n = len(closed)
    tp1 = sum(1 for s in closed if s["tp1_hit"])
    wins = sum(1 for s in closed if s["net_r"] > 0)
    equity, peak, dd, cum = [], 0.0, 0.0, 0.0
    for s in closed:
        cum += s["net_r"]
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
        equity.append({"ts": s["exit_ts"], "r": round(cum, 6)})
    months: "OrderedDict[str, dict]" = OrderedDict()
    for s in closed:
        key = datetime.fromtimestamp(s["exit_ts"], TAIPEI).strftime("%Y-%m")
        m = months.setdefault(key, {"month": key, "count": 0, "wins": 0, "losses": 0, "r": 0.0})
        m["count"] += 1
        m["wins"] += 1 if s["net_r"] > 0 else 0
        m["losses"] += 1 if s["net_r"] <= 0 else 0
        m["r"] = round(m["r"] + s["net_r"], 6)
    return {
        "closed": n,
        "open": open_n,
        "tp1_rate": round(tp1 / n, 4) if n else None,
        "win_rate": round(wins / n, 4) if n else None,
        "wins": wins,
        "losses": n - wins,
        "tp2": sum(1 for s in closed if s["best_tp"] >= 2),
        "tp3": sum(1 for s in closed if s["best_tp"] >= 3),
        "avg_r": round(cum / n, 6) if n else None,
        "avg_gross_r": round(sum(s["gross_r"] for s in closed) / n, 6) if n else None,
        "total_r": round(cum, 6),
        "max_drawdown_r": round(dd, 6),
        "ambiguous": sum(1 for s in closed if s["ambiguous"]),
        "small_sample": n < 30,
        "equity": equity,
        "monthly": list(reversed(months.values())),
    }


# ---- 固定倉位（使用者 2026-12-09：每筆交易本金固定 15000 U）----
# 系統內部仍以 R（止損距離的倍數）計算；顯示金額時換成「占倉位的報酬率」：
#   報酬率 = R × 止損距離 ÷ 進場價。網頁再乘上每筆倉位（U）。
R_FIELDS = ("net_r", "gross_r", "cost_r", "float_r", "avg_r", "total_r")


def ret_factor(row: dict) -> float:
    if row.get("risk_pct"):
        return row["risk_pct"] / 100
    e, s = row.get("entry"), row.get("stop")
    return abs(e - s) / e if e and s is not None else 0.0


def as_ret(row: dict) -> dict:
    """一筆訊號／交易的 R 欄位 → 占倉位的報酬率（小數）。"""
    f = ret_factor(row)
    out = dict(row)
    for k in ("net_r", "gross_r", "cost_r", "float_r"):
        if out.get(k) is not None:
            out[k] = out[k] * f
    return out


# ---- 持倉中的即時浮動損益（v0.4.45）----
def float_pnl(sg: dict, price: float | None, now: float, costs) -> dict | None:
    """進行中訊號用「現價」假設平倉，算浮動損益（占倉位的報酬率，小數；網頁再乘每筆倉位 U）。

    與結算規則（app/grading.py）一致：
    - 已在 TP1 分批出場：TP1 出場的比例按 TP1 價已實現（有 TP2 的單 70%，沒有 TP2 的 50%，雷達小幣新單 70%），其餘按現價浮動，兩者合併。
    - 成本：進場一次、每段出場各一次（手續費＋滑價），持有期間每 8 小時一次資金費率（從訊號 K 線收盤起算）。
    """
    entry = sg.get("entry")
    if not price or not entry:
        return None
    s = 1 if sg["direction"] == "LONG" else -1
    partial = bool(sg.get("tp1_hit")) and sg.get("tp1") and \
        sg.get("exit_plan") not in ("full_at_tp1", "full_at_tp2")
    from app.grading import tp1_fraction
    f = tp1_fraction(sg.get("exit_plan"))
    legs = [(f, sg["tp1"]), (1.0 - f, price)] if partial else [(1.0, price)]
    side = costs.fee_rate + costs.slippage_rate
    hours = max(0.0, now - (sg.get("bar_close_ts") or now)) / 3600
    gross = sum(w * s * (px - entry) for w, px in legs) / entry
    cost = (entry * side + sum(w * px * side for w, px in legs)
            + entry * costs.funding_rate_8h * hours / 8) / entry
    out = {"float_r": round(gross - cost, 6), "float_gross": round(gross, 6),
           "float_cost": round(cost, 6), "realized": None, "tp1_frac": f if partial else None}
    if partial:
        out["realized"] = tp1_realized(sg, costs)
    return out


def tp1_realized(sg: dict, costs) -> float | None:
    """進行中、已在 TP1 分批出場的單：TP1 那一段已落袋的損益（占倉位的報酬率，小數）。
    TP1 價差，扣掉該比例的進場成本與那一段的出場成本（與 float_pnl 的 realized 相同）。不符合就回 None。"""
    entry, tp1 = sg.get("entry"), sg.get("tp1")
    if not entry or not tp1 or not sg.get("tp1_hit") or sg.get("exit_plan") in ("full_at_tp1", "full_at_tp2"):
        return None
    from app.grading import tp1_fraction
    f = tp1_fraction(sg.get("exit_plan"))
    s = 1 if sg["direction"] == "LONG" else -1
    side = costs.fee_rate + costs.slippage_rate
    return round(f * (s * (tp1 - entry) - (entry + tp1) * side) / entry, 6)
