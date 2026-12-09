"""績效統計：以 R（風險倍數）為單位，同時列出樣本數。"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))


def summarise(signals: list[dict]) -> dict:
    """signals：已依出場時間無關的任意順序；只統計 status=CLOSED 的。"""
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
        equity.append({"ts": s["exit_ts"], "r": round(cum, 3)})
    months: "OrderedDict[str, dict]" = OrderedDict()
    for s in closed:
        key = datetime.fromtimestamp(s["exit_ts"], TAIPEI).strftime("%Y-%m")
        m = months.setdefault(key, {"month": key, "count": 0, "wins": 0, "losses": 0, "r": 0.0})
        m["count"] += 1
        m["wins"] += 1 if s["net_r"] > 0 else 0
        m["losses"] += 1 if s["net_r"] <= 0 else 0
        m["r"] = round(m["r"] + s["net_r"], 3)
    return {
        "closed": n,
        "open": open_n,
        "tp1_rate": round(tp1 / n, 4) if n else None,
        "win_rate": round(wins / n, 4) if n else None,
        "wins": wins,
        "losses": n - wins,
        "tp2": sum(1 for s in closed if s["best_tp"] >= 2),
        "tp3": sum(1 for s in closed if s["best_tp"] >= 3),
        "avg_r": round(cum / n, 3) if n else None,
        "avg_gross_r": round(sum(s["gross_r"] for s in closed) / n, 3) if n else None,
        "total_r": round(cum, 3),
        "max_drawdown_r": round(dd, 3),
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
