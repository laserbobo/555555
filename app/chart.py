"""幣種圖表頁資料（概念參考 R003 看盤頁：K 線＋價位線＋歷史訊號＋量＋MACD＋綜合判斷）。

全部用我們自己已經算好的資料：K 線（資料庫）、訊號（資料庫，進場／止損／目標在發布時鎖定）、
趨勢判斷（state.trend_state，與四道門門 2 相同）。摘要只用已收盤 K 線。"""
from __future__ import annotations

import bisect

from app.indicators import Candle, ema
from app.metrics import as_ret
from app.models import daily_from_4h
from app.state import WORD, trend_state
from app.strategies import VEGAS_PARAMS

TF_SEC = {"1h": 3600, "4h": 14400, "1d": 86400}
TF_NAME = {"1h": "1 小時", "4h": "4 小時", "1d": "日線", "1w": "週線"}


def _weekly(daily: list[Candle]) -> list[Candle]:
    g: dict[int, list[Candle]] = {}
    for c in daily:
        wk = (c.ts - 4 * 86400) // (7 * 86400)  # 以週一 00:00 UTC 分週
        g.setdefault(wk, []).append(c)
    return [Candle(v[0].ts, v[0].open, max(x.high for x in v), min(x.low for x in v), v[-1].close,
                   sum(x.volume for x in v)) for _, v in sorted(g.items())]


def _macd(closes: list[float]) -> tuple[list, list, list]:
    f, s = ema(closes, 12), ema(closes, 26)
    dif = [(a - b) if a is not None and b is not None else None for a, b in zip(f, s)]
    first = next((i for i, v in enumerate(dif) if v is not None), None)
    dea: list = [None] * len(closes)
    if first is not None:
        sig = ema([v for v in dif[first:]], 9)  # type: ignore[misc]
        for j, v in enumerate(sig):
            dea[first + j] = v
    hist = [(a - b) * 2 if a is not None and b is not None else None for a, b in zip(dif, dea)]
    return dif, dea, hist


def _vegas_lines(closes: list[float], off: int) -> dict:
    """Vegas 策略實際用的 EMA（週期取自策略參數）；只裁出畫面範圍，資料不足的位置為 None。"""
    p = VEGAS_PARAMS
    return {str(n): ema(closes, n)[off:] for n in (p["fast"], *p["tunnel"], *p["trend"])}


def _bias(cs: list[Candle]) -> dict:
    if len(cs) < 60:
        return {"dir": None, "text": "資料不足", "state": ""}
    d, st = trend_state(cs)
    return {"dir": d, "text": WORD[d] if d else ("有分歧" if st == "有分歧" else "方向不明"), "state": st}


def _second_target(s: dict):
    return s.get("tp2") or s.get("tp3")


def chart_payload(tf: str, c4: list[Candle], c1: list[Candle], sigs: list[dict], bars: int, now: int,
                  names: dict) -> dict:
    sec = TF_SEC[tf]
    if tf == "4h":
        base = c4
    elif tf == "1h":
        base = c1
    else:
        base = [c for _, c in daily_from_4h(c4)]
    if not base:
        return {"tf": tf, "candles": [], "note": "這個週期還沒有資料"}
    forming = base[-1].ts + sec > now
    closed = base[:-1] if forming else base
    closes = [c.close for c in base]
    dif, dea, hist = _macd(closes)
    show = base[-bars:]
    off = len(base) - len(show)
    out_c = [[c.ts, c.open, c.high, c.low, c.close, c.volume] for c in show]

    # ---- 綜合判斷（只用已收盤 K 線）
    summ: dict = {"tf_name": TF_NAME[tf]}
    nclosed = len(closed)
    if nclosed >= 22:
        v = closed[-1].volume
        avg = sum(c.volume for c in closed[-21:-1]) / 20
        summ["vol_ratio"] = round(v / avg, 2) if avg else None
    hc = [h for h in hist[:nclosed] if h is not None]
    if len(hc) >= 2:
        h0, h1 = hc[-1], hc[-2]
        side = "偏多" if h0 > 0 else "偏空" if h0 < 0 else "零軸"
        mom = "動能增強" if abs(h0) > abs(h1) and (h0 > 0) == (h1 > 0) else "動能減弱"
        summ["macd"] = f"{side}・{mom}"
    summ["self"] = _bias(closed)
    if tf == "1h":
        hi_tf, hi_cs = "4h", [c for c in c4 if c.ts + 14400 <= now]
    elif tf == "4h":
        hi_tf, hi_cs = "1d", [c for end, c in daily_from_4h([c for c in c4 if c.ts + 14400 <= now]) if end <= now]
    else:
        hi_tf, hi_cs = "1w", _weekly(closed)
        if hi_cs and hi_cs[-1].ts + 7 * 86400 > now:
            hi_cs = hi_cs[:-1]
    summ["higher"] = {**_bias(hi_cs), "tf_name": TF_NAME[hi_tf]}

    # ---- 訊號：標在「進場那根」（訊號 K 線收盤時間所在的 K 線）
    t0 = show[0].ts
    t_end = show[-1].ts + sec

    starts = [c.ts for c in show]

    def at(ts: int | None):  # 有休市缺口（原油）也對得上
        if ts is None or ts <= t0 or ts > t_end:
            return None
        return bisect.bisect_right(starts, ts - 1) - 1

    marks, current = [], []
    for s in sigs:
        x = as_ret(s)
        p = s.get("params") or {}
        row = {"id": s["id"], "strategy": s["strategy"], "strategy_name": names.get(s["strategy"], s["strategy"]),
               "direction": s["direction"], "entry": s["entry"], "stop": s["stop"], "tp1": s["tp1"],
               "tp2": _second_target(s), "status": s["status"], "exit_reason": s.get("exit_reason"),
               "tp1_hit": s.get("tp1_hit"), "best_tp": s.get("best_tp"), "net_r": x.get("net_r"),
               "bar_close_ts": s["bar_close_ts"], "exit_ts": s.get("exit_ts"), "paper": bool(p.get("paper")),
               "grade": p.get("grade"), "tf": s.get("tf"), "mode": s.get("mode"),
               "exit_plan": s.get("exit_plan"), "max_hold_bars": s.get("max_hold_bars")}
        row["i"] = at(s["bar_close_ts"])
        row["exit_i"] = at(s.get("exit_ts"))
        if s["status"] == "OPEN" and s.get("mode") != "backtest":
            current.append(row)
        if row["i"] is not None or row["exit_i"] is not None or (s["status"] == "OPEN" and s.get("mode") != "backtest"):
            marks.append(row)
    marks.sort(key=lambda r: r["bar_close_ts"])
    current.sort(key=lambda r: r["bar_close_ts"], reverse=True)
    summ["open_signals"] = [f"{'做多' if r['direction'] == 'LONG' else '做空'}・{r['strategy_name']}" for r in current]
    return {"tf": tf, "tf_sec": sec, "candles": out_c, "forming": forming,
            "next_close": base[-1].ts + sec if forming else None,
            "macd": {"dif": dif[off:], "dea": dea[off:], "hist": hist[off:]},
            # 策略只跑 4 小時，其他週期的同名均線不是策略看的那幾條，所以不給
            "vegas": _vegas_lines(closes, off) if tf == "4h" else None,
            "signals": marks, "current": current, "summary": summ}
