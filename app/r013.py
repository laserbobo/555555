"""R013（Phyrex「Alpha＋合約監控」）三項：全部只顯示＋回測，不影響現行通知與模擬單規則（使用者 2026-12-13）。

I-041 訊號實測計分卡：每個策略「命中率」（扣成本後賺錢的比例）對照「隨機基準」
      （同市場、同方向、同持有時間，隨便哪個時間點進場，扣同樣成本後賺錢的比例），
      以及扣成本後的報酬減去「隨機進場平均報酬」與「同期 BTC 漲跌」＝超額報酬。
I-042 狀態轉變提前出場：疊在現行實際規則上（超級趨勢＝1H 確認＋分數≥90；其他照原規則），
      持倉期間逐根 1H 檢查「針頂／針底」「主動賣盤占優」「爆量反向 K」，觸發就在那根 1H 收盤出場，
      對照現行出場；全期、前半段、後半段分開看。
      幣安持倉量（OI）與多空比歷史只保留約 30 天，原文的「持倉背離」「出貨風險（OI 增＋價跌）」無法回測歷年，
      這裡用價量替代（爆量反向 K），並如實標示。
I-043 雷達「點火＋空頭擁擠」：只能即時偵測並往後追蹤 1h／4h／24h 表現（同樣因為 OI／多空比沒有長歷史，不能回測歷年）。
"""
from __future__ import annotations

import bisect
from typing import Any

from app.grading import grade
from app.indicators import Candle, atr

H1 = 3600
H4 = 14400

# ---- I-042 狀態條件（1H，參數固定，沒有針對資料調整）----
PIN_LOOKBACK = 72      # 創 72 小時新高／新低
PIN_ATR = 1.5          # 收盤離最高（最低）≥ 1.5 個 1H ATR（原文小幣用 5%，大幣改用 ATR 才有意義）
VOL_AVG = 24           # 量比的基準：前 24 根 1H 平均
TAKER_VOL_X = 2.0      # 主動賣盤占優：量 ≥ 2 倍
TAKER_SHARE = 0.40     # 且主動買 ≤ 40%（空單反之：主動買 ≥ 60%）
DUMP_VOL_X = 3.0       # 爆量反向 K：量 ≥ 3 倍
DUMP_ATR = 1.0         # 且實體反向 ≥ 1 個 1H ATR

CONDS = {   # 網頁列名用短名，定義寫在說明文字
    "pin": "針頂／針底",
    "taker": "主動賣盤占優",
    "dump": "爆量反向 K",
    "any": "任一",
}
COND_DESC = {
    "pin": "創 72 小時新高（新低）後收盤收回 ≥1.5 個 1H ATR",
    "taker": "量 ≥2 倍、主動買 ≤40% 的陰線（空單反之）",
    "dump": "量 ≥3 倍、反向實體 ≥1 個 1H ATR；出貨風險的價量替代",
}
MODES = {
    "any": "觸發就出場",
    "profit": "有浮盈才出",
}


def state_flags(h1: list[Candle]) -> dict[str, tuple[list[bool], list[bool]]]:
    """每根 1H 收盤時，對多單不利／對空單不利的狀態：{條件: (對多單, 對空單)}。只用該根與之前的資料。"""
    n = len(h1)
    a = atr(h1, 14)
    pre = [0.0]
    for c in h1:
        pre.append(pre[-1] + c.volume)
    out: dict[str, tuple[list[bool], list[bool]]] = {k: ([False] * n, [False] * n) for k in ("pin", "taker", "dump")}
    for j in range(max(PIN_LOOKBACK, VOL_AVG, 14), n):
        c, aj = h1[j], a[j - 1]
        if not aj:
            continue
        avg = (pre[j] - pre[j - VOL_AVG]) / VOL_AVG
        vx = c.volume / avg if avg > 0 else 0.0
        win = h1[j - PIN_LOOKBACK: j]
        if c.high >= max(x.high for x in win) and c.high - c.close >= PIN_ATR * aj:
            out["pin"][0][j] = True
        if c.low <= min(x.low for x in win) and c.close - c.low >= PIN_ATR * aj:
            out["pin"][1][j] = True
        tb = getattr(c, "taker_buy", None)
        if tb is not None and c.volume > 0 and vx >= TAKER_VOL_X:
            share = tb / c.volume
            if share <= TAKER_SHARE and c.close < c.open:
                out["taker"][0][j] = True
            if share >= 1 - TAKER_SHARE and c.close > c.open:
                out["taker"][1][j] = True
        if vx >= DUMP_VOL_X:
            if c.open - c.close >= DUMP_ATR * aj:
                out["dump"][0][j] = True
            if c.close - c.open >= DUMP_ATR * aj:
                out["dump"][1][j] = True
    return out


def has_taker(h1: list[Candle]) -> bool:
    return any(getattr(c, "taker_buy", None) is not None for c in h1[-500:])


def live_trades(strategy: str, sigs, flags4, candles: list[Candle], h1: list[Candle], settings, market_key: str,
                btc_close: dict | None, warmup: int, stop_cap: float, cond: dict) -> list[dict]:
    """現行實際規則的交易，全部用 1H 逐根重算（同一把尺）：
    - 有分數門檻的策略（超級趨勢）：訊號後第一根 1H 收盤要順向、分數 ≥ 門檻才進場，進場價＝那根 1H 收盤；
    - 其他：4H 收盤價進場。止損 > 10% 不做；同標的同策略一次一筆（以現行出場時間判斷，各方案用同一批交易）。
    每筆附各方案（條件 × 出場方式）的淨 R。"""
    from app.score import score_signal
    from app.strategies import WB_GATES
    gate = WB_GATES.get(strategy)
    h1_ts = [c.ts for c in h1]
    idx4 = {c.ts: i for i, c in enumerate(candles)}
    costs = settings.costs
    out: list[dict] = []
    busy = 0
    for s in sigs:
        if s.bar_index < warmup - 1:
            continue
        if not s.entry or abs(s.entry - s.stop) / s.entry * 100 > stop_cap:
            continue
        bar_close = s.bar_ts + H4
        if bar_close < busy:
            continue
        k = bisect.bisect_left(h1_ts, bar_close)
        if k >= len(h1):
            break
        sg = 1 if s.direction == "LONG" else -1
        entry, start = s.entry, k
        if gate:
            first = h1[k]
            if (first.close - s.entry) * sg <= 0:
                continue
            entry = first.close
            if (s.stop - entry) * sg >= 0 or (s.tp1 - entry) * sg <= 0:
                continue
            sc = score_signal(candles[: s.bar_index + 1], s.direction, market_key, btc_close, h1[k: k + 1],
                              h1[max(0, k - 200): k])
            if not sc or sc.get("score") is None or sc["score"] < gate:
                continue
            start = k + 1
        maxh = s.max_hold_bars * 4
        bars = h1[start: start + maxh]
        side4 = None if flags4 is None else (flags4[0] if sg > 0 else flags4[1])
        ef = []
        for c in bars:
            i4 = idx4.get(c.ts - c.ts % H4)
            ef.append(bool(side4 is not None and i4 is not None and (c.ts + H1) % H4 == 0 and side4[i4]))
        base = grade(s.direction, entry, s.stop, s.tp1, s.tp2, s.tp3, s.exit_plan, maxh, bars, H1, costs, exit_flags=ef)
        if base.status != "CLOSED":
            break   # 資料尾端尚未結束
        busy = base.exit_ts or bar_close
        var: dict[str, float] = {}
        for ck in CONDS:
            keys = ("pin", "taker", "dump") if ck == "any" else (ck,)
            cf = [any(cond[x][0 if sg > 0 else 1][start + i] for x in keys) for i in range(len(bars))]
            for mk in MODES:
                e2 = [ef[i] or (cf[i] and (mk == "any" or (bars[i].close - entry) * sg > 0)) for i in range(len(bars))]
                if e2 == ef:
                    var[f"{ck}:{mk}"] = base.net_r
                    continue
                o = grade(s.direction, entry, s.stop, s.tp1, s.tp2, s.tp3, s.exit_plan, maxh, bars, H1, costs, exit_flags=e2)
                var[f"{ck}:{mk}"] = o.net_r if o.status == "CLOSED" else base.net_r
        entry_ts = bars[0].ts if bars else bar_close
        out.append({"market": market_key, "strategy": strategy, "direction": s.direction,
                    "bar_close_ts": bar_close, "entry_ts": entry_ts, "exit_ts": base.exit_ts or entry_ts,
                    "net_r": base.net_r, "exit_reason": base.exit_reason,
                    "risk_pct": round(abs(entry - s.stop) / entry * 100, 4), "var": var,
                    # R014 交易分級用：訊號 K 線位置、進場價、進場當下已收盤的 1H 根數
                    "bar_index": s.bar_index, "entry": entry, "stop": s.stop, "h1_known": start})
    return out


# ---- I-041 隨機基準 ----
HOLD_BUCKETS = (4, 8, 12, 24, 48, 72, 120, 168, 240, 360, 480, 720)
RAND_STEP = 4   # 每 4 根 1H 取一個隨機進場點


def _bucket(h: float) -> int:
    return min(HOLD_BUCKETS, key=lambda b: abs(b - h))


class RandomBase:
    """同市場、同方向、同持有時間（分桶）：全期每 4 小時進場一次，扣同樣的手續費＋滑價＋資金費率後，
    賺錢的比例與平均報酬。"""

    def __init__(self, h1: list[Candle], costs):
        self.closes = [c.close for c in h1]
        self.costs = costs
        self.cache: dict = {}

    def get(self, direction: str, hours: float) -> tuple[float | None, float | None]:
        h = _bucket(hours)
        key = (direction, h)
        if key not in self.cache:
            sg = 1 if direction == "LONG" else -1
            cs = self.closes
            cost = 2 * (self.costs.fee_rate + self.costs.slippage_rate) + self.costs.funding_rate_8h * h / 8
            rs = [sg * (cs[i + h] / cs[i] - 1) - cost for i in range(0, len(cs) - h, RAND_STEP)]
            self.cache[key] = (sum(1 for x in rs if x > 0) / len(rs), sum(rs) / len(rs)) if rs else (None, None)
        return self.cache[key]


def _btc_at(btc_close: dict | None, ts: int, btc_h1: dict | None = None) -> float | None:
    """ts 當下最後一根已收盤 K 線的 BTC 收盤價（有 1H 用 1H，否則 4H）。"""
    for d, step in ((btc_h1, H1), (btc_close, H4)):
        if not d:
            continue
        k = ts - ts % step - step
        for _ in range(3):
            if k in d:
                return d[k]
            k -= step
    return None


def annotate(trades: list[dict], rb: RandomBase, btc_close: dict | None, btc_h1: dict | None = None) -> None:
    """每筆加上：報酬（占倉位）、命中、隨機基準命中率與平均報酬、同期 BTC 漲跌。"""
    for t in trades:
        ret = t["net_r"] * t["risk_pct"] / 100
        hours = max(1.0, (t["exit_ts"] - t["entry_ts"]) / 3600)
        p, m = rb.get(t["direction"], hours)
        b0, b1 = _btc_at(btc_close, t["entry_ts"], btc_h1), _btc_at(btc_close, t["exit_ts"], btc_h1)
        t.update({"ret": ret, "hit": ret > 0, "rand_hit": p, "rand_ret": m,
                  "btc_ret": (b1 / b0 - 1) if b0 and b1 else None})


def market_study(market_key: str, per: dict, candles: list[Candle], h1: list[Candle], settings,
                 btc_close: dict | None, warmup: int, stop_cap: float, btc_h1: dict | None = None) -> list[dict]:
    """單一市場：per = {策略: (訊號, 4H 出場旗標)} → 現行實際規則的交易（含 I-042 各方案與 I-041 基準）。"""
    if not h1 or not candles:
        return []
    cond = state_flags(h1)
    rb = RandomBase(h1, settings.costs)
    out: list[dict] = []
    for strategy, (sigs, flags4) in per.items():
        ts = live_trades(strategy, sigs, flags4, candles, h1, settings, market_key, btc_close, warmup, stop_cap, cond)
        annotate(ts, rb, btc_close, btc_h1)
        out += ts
    tk = has_taker(h1)
    for t in out:
        t["taker_data"] = tk
    return out


# ---- 彙整 ----
def _dd(rets: list[tuple[int, float]]) -> float:
    cum = peak = dd = 0.0
    for _, x in sorted(rets):
        cum += x
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    return dd


def _grp(rows: list[tuple[int, int, float]], mid: int) -> dict:
    """rows = [(進場時間, 出場時間, 占倉位報酬)]。"""
    xs = [r for _, _, r in rows]
    n = len(xs)
    first = [r for ts, _, r in rows if ts < mid]
    second = [r for ts, _, r in rows if ts >= mid]
    return {"n": n, "win_rate": round(sum(1 for x in xs if x > 0) / n, 4) if n else None,
            "avg": sum(xs) / n if n else None, "total": sum(xs),
            "max_dd": _dd([(e, r) for _, e, r in rows]),
            "h1_n": len(first), "h1_total": sum(first), "h2_n": len(second), "h2_total": sum(second)}


def exit_compare(trades: list[dict], names: dict) -> dict:
    """I-042：每個策略＋四策略合計，現行 vs 條件 × 出場方式。前後半段以全部交易的期間中點切開。"""
    if not trades:
        return {"rows": []}
    lo = min(t["entry_ts"] for t in trades)
    hi = max(t["entry_ts"] for t in trades)
    mid = lo + (hi - lo) // 2

    def block(ts: list[dict]) -> list[dict]:
        f = [t["risk_pct"] / 100 for t in ts]
        rows = [{"key": "base", "label": "現行（1H 逐根重算）", **_grp([(t["entry_ts"], t["exit_ts"], t["net_r"] * k)
                                                               for t, k in zip(ts, f)], mid), "changed": 0}]
        for ck, cl in CONDS.items():
            for mk, ml in MODES.items():
                key = f"{ck}:{mk}"
                g = _grp([(t["entry_ts"], t["exit_ts"], t["var"][key] * k) for t, k in zip(ts, f)], mid)
                g.update({"key": key, "cond": ck, "mode": mk, "label": f"{cl}・{ml}",
                          "changed": sum(1 for t in ts if abs(t["var"][key] - t["net_r"]) > 1e-12)})
                rows.append(g)
        return rows

    out = []
    for st in list(names) + sorted({t["strategy"] for t in trades} - set(names)):
        ts = [t for t in trades if t["strategy"] == st]
        out.append({"strategy": st, "strategy_name": names.get(st, st), "n": len(ts), "rows": block(ts)})
    out.append({"strategy": "all", "strategy_name": "四策略合計", "n": len(trades), "rows": block(trades)})
    return {"rows": out, "mid": mid, "from": lo, "to": hi, "desc": COND_DESC,
            "taker_data": all(t.get("taker_data") for t in trades),
            "markets": sorted({t["market"] for t in trades})}


def _score(ts: list[dict]) -> dict:
    n = len(ts)
    if not n:
        return {"n": 0}
    rh = [t["rand_hit"] for t in ts if t.get("rand_hit") is not None]
    rr = [t["ret"] - t["rand_ret"] for t in ts if t.get("rand_ret") is not None]
    br = [t["ret"] - t["btc_ret"] for t in ts if t.get("btc_ret") is not None]
    hit = sum(1 for t in ts if t["hit"]) / n
    rand = sum(rh) / len(rh) if rh else None
    return {"n": n, "hits": sum(1 for t in ts if t["hit"]), "hit_rate": round(hit, 4),
            "rand_hit": round(rand, 4) if rand is not None else None,
            "edge_pp": round((hit - rand) * 100, 1) if rand is not None else None,
            "avg_ret": sum(t["ret"] for t in ts) / n,
            "ex_rand": sum(rr) / len(rr) if rr else None,
            "ex_btc": sum(br) / len(br) if br else None}


def scorecard(trades: list[dict], names: dict) -> list[dict]:
    """I-041（回測）：現行實際規則的交易，命中率對照隨機基準、超額報酬（對隨機、對同期 BTC）；全期與前後半段。"""
    if not trades:
        return []
    lo = min(t["entry_ts"] for t in trades)
    hi = max(t["entry_ts"] for t in trades)
    mid = lo + (hi - lo) // 2
    out = []
    keys = list(names) + sorted({t["strategy"] for t in trades} - set(names))
    for st in keys + ["all"]:
        ts = trades if st == "all" else [t for t in trades if t["strategy"] == st]
        out.append({"strategy": st, "strategy_name": "四策略合計" if st == "all" else names.get(st, st),
                    "all": _score(ts), "first": _score([t for t in ts if t["entry_ts"] < mid]),
                    "second": _score([t for t in ts if t["entry_ts"] >= mid])})
    return out


def report(trades: list[dict], names: dict) -> dict:
    return {"exit_compare": exit_compare(trades, names), "scorecard": scorecard(trades, names)}


# ---- I-041（即時）：上線後模擬單的命中率 ----
def live_scorecard(signals: list[dict], now: int, names: dict, bt: list[dict] | None) -> list[dict]:
    """signals：已轉成占倉位報酬（as_ret）的即時模擬單。近 30 天與全期的命中率、平均，附回測的隨機基準。"""
    closed = [s for s in signals if s.get("status") == "CLOSED" and s.get("net_r") is not None]
    btm = {x["strategy"]: x for x in (bt or [])}
    out = []
    for st in list(names) + ["all"]:
        ts = closed if st == "all" else [s for s in closed if s["strategy"] == st]
        if st != "all" and not ts and st not in btm:
            continue

        def g(xs):
            n = len(xs)
            return {"n": n, "hit_rate": round(sum(1 for x in xs if x["net_r"] > 0) / n, 4) if n else None,
                    "avg": sum(x["net_r"] for x in xs) / n if n else None}
        recent = [s for s in ts if (s.get("exit_ts") or s.get("bar_close_ts") or 0) >= now - 30 * 86400]
        b = (btm.get(st) or {}).get("all") or {}
        out.append({"strategy": st, "strategy_name": "全部策略合計" if st == "all" else names.get(st, st),
                    "d30": g(recent), "all": g(ts), "bt": b or None})
    return out


# ---- I-043 雷達點火＋空頭擁擠（即時；只顯示＋往後追蹤）----
IGNITE_CHG = 0.10          # 60 分鐘內漲 ≥ 10%
IGNITE_VOL_X = 3.0         # 該小時成交額 ≥ 前 7 天小時均值 3 倍
IGNITE_GAP = 3600          # 同一幣相隔 ≥ 1 小時才算新的一次（原文）
CROWD_FUNDING = -0.0005    # 資金費率（8 小時口徑）≤ −0.05%
CROWD_PREMIUM = -0.003     # 永續對指數溢價 ≤ −0.3%
CROWD_TOP_LS = 1.0         # 大戶多空比 ≤ 1.0（大戶偏空）
CROWD_OI_24H = 0.10        # 持倉量 24h ≥ +10%（空單持續加碼）
CROWD_MIN = 2              # 四項至少兩項 → 「點火＋空頭擁擠」
TRACK_KEEP = 600


def ignition(klines: list[list], now: int) -> dict | None:
    """klines：幣安 1H 原始 K 線（含未收盤那根）。取「最後一根已收盤」與「目前這根」兩個不超過 60 分鐘的視窗，
    漲幅取大者；成交額（USDT）對前 168 根已收盤的小時均值。"""
    rows = [k for k in klines if int(k[0]) // 1000 <= now]
    if len(rows) < 30:
        return None
    closed = [k for k in rows if int(k[0]) // 1000 + 3600 <= now]
    cur = rows[-1] if rows[-1] not in closed else None
    if not closed:
        return None
    hist = closed[-169:-1]
    avg = sum(float(k[7]) for k in hist) / len(hist) if hist else 0.0
    best = None
    for k in [closed[-1]] + ([cur] if cur else []):
        o, c, qv = float(k[1]), float(k[4]), float(k[7])
        if o <= 0:
            continue
        chg = c / o - 1
        vx = qv / avg if avg > 0 else 0.0
        if best is None or chg > best["chg_1h"]:
            best = {"chg_1h": chg, "vol_x": vx}
    if best is None:
        return None
    best["ignite"] = best["chg_1h"] >= IGNITE_CHG and best["vol_x"] >= IGNITE_VOL_X
    return best


def crowd(r: dict) -> dict:
    """空頭擁擠四項（缺資料的項目不算符合）。"""
    items = []
    f, p, t, oi = r.get("funding_last"), r.get("premium"), r.get("top_ls"), r.get("oi_24h")
    if f is not None and f <= CROWD_FUNDING:
        items.append(f"資金費率 {f * 100:+.3f}%（≤ {CROWD_FUNDING * 100:.2f}%）")
    if p is not None and p <= CROWD_PREMIUM:
        items.append(f"溢價 {p * 100:+.2f}%（≤ {CROWD_PREMIUM * 100:.1f}%）")
    if t is not None and t <= CROWD_TOP_LS:
        items.append(f"大戶多空比 {t:.2f}（≤ {CROWD_TOP_LS:.1f}）")
    if oi is not None and oi >= CROWD_OI_24H:
        items.append(f"持倉量 24h {oi * 100:+.1f}%（≥ +{CROWD_OI_24H * 100:.0f}%）")
    return {"score": len(items), "items": items}


def track(events: list[dict], coins: list[dict], prices: dict[str, float], now: int) -> list[dict]:
    """記錄新的點火事件並更新舊事件 1h／4h／24h 價格（每輪雷達約 15 分鐘，價格為取樣值）。純函式，回傳新清單。"""
    events = [dict(e) for e in events]
    last: dict[str, int] = {}
    for e in events:
        last[e["coin"]] = max(last.get(e["coin"], 0), e["ts"])
    btc = prices.get("BTC")
    for c in coins:
        ig = c.get("ignite_info") or {}
        if not ig.get("ignite") or not c.get("price"):
            continue
        if c["coin"] in last and now - last[c["coin"]] < IGNITE_GAP:
            continue
        cr = c.get("crowd") or {"score": 0, "items": []}
        events.append({"coin": c["coin"], "ts": now, "price": c["price"], "btc": btc,
                       "chg_1h": ig["chg_1h"], "vol_x": ig["vol_x"], "crowd": cr["score"], "crowd_items": cr["items"],
                       "kind": "ignite_crowd" if cr["score"] >= CROWD_MIN else "ignite"})
        last[c["coin"]] = now
    for e in events:
        if e.get("done"):
            continue
        p = prices.get(e["coin"])
        age = now - e["ts"]
        if p:
            e["max_up"] = max(e.get("max_up") or 0.0, p / e["price"] - 1)
            e["max_down"] = min(e.get("max_down") or 0.0, p / e["price"] - 1)
        for h, k in ((1, "p1h"), (4, "p4h"), (24, "p24h")):
            if age >= h * 3600 and e.get(k) is None and p:
                e[k] = p
                if btc:
                    e["b" + k] = btc
        if age >= 26 * 3600:
            e["done"] = True
    return events[-TRACK_KEEP:]


def ignite_stats(events: list[dict], cost: float) -> list[dict]:
    """依類型（點火／點火＋空頭擁擠）統計 1h／4h／24h：上漲（扣來回成本）比例、平均漲跌、相對同期 BTC。"""
    out = []
    for kind, label in (("ignite", "只有點火"), ("ignite_crowd", "點火＋空頭擁擠"), ("all", "全部點火")):
        es = events if kind == "all" else [e for e in events if e.get("kind") == kind]
        row: dict[str, Any] = {"kind": kind, "label": label, "n": len(es)}
        for k in ("p1h", "p4h", "p24h"):
            done = [e for e in es if e.get(k)]
            rets = [e[k] / e["price"] - 1 - cost for e in done]
            ex = [e[k] / e["price"] - 1 - cost - (e["b" + k] / e["btc"] - 1) for e in done if e.get("btc") and e.get("b" + k)]
            row[k] = {"n": len(done), "hit": round(sum(1 for x in rets if x > 0) / len(rets), 4) if rets else None,
                      "avg": sum(rets) / len(rets) if rets else None, "ex_btc": sum(ex) / len(ex) if ex else None}
        out.append(row)
    return out
