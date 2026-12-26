"""使用者的「個人交易模型手冊 V1.0」六大模型（R009），轉成客觀、可回測的規則。

共同原則（對應手冊「統一進場、止盈、止損規則」）：
- 只用到第 i 根為止「已確認」的資料：擺動點要等右側 PIVOT_K 根收完才算數，日線要整天收完才算數。
- 「有效反應」＝ reaction()：K 線碰到關鍵位（容差 TOUCH_ATR×ATR）後收盤回到關鍵位內側，且符合其一：
  收針（影線 ≥ 2 倍實體、且 ≥ 全長一半）／吞沒（實體包住前一根反向實體）／假突破收回（刺穿 ≥ 0.1 ATR 後收回）。
- 止損＝關鍵位或反應 K 線極值外側，再加 SL_BUFFER_ATR×ATR 緩衝；風險 > MAX_RISK_ATR×ATR 不做（追價風險）。
- 止盈＝依手冊找「前高／前低／下一個關鍵位／型態推算」，由近到遠排序，不足 MIN_R 倍風險的目標丟掉；
  第一個為 TP1，第二個為 TP2。有 TP2：TP1 出 70%（2026-12-10 起，原一半）、止損移到進場價、其餘 30% 到 TP2；只有 TP1：全部在 TP1 出場；
  一個合格目標都沒有：本次不進場（報酬風險比不夠）。
- 持有超過 MAX_HOLD 根 K 線以收盤出場。同模型同方向訊號之間至少間隔 COOLDOWN 根。
所有參數都在 PARAMS，可調整後重新回測；改了規則要升版本號（績效按版本分開）。

r009-v2（v1 真實回測 A／B／C 大虧後的結構修正，不是調參數）：
- 止損至少 0.75 ATR；預估來回成本 > 風險 15% 不做（v1 止損常貼著關鍵位，成本就吃掉一大塊）。
- 第一目標至少 1.5 倍風險（v1 是 1 倍；扣成本後 1 倍目標幾乎沒有空間）。
- 同一個關鍵位／同一條趨勢線／同一個一測點／同一個區間邊界只做一次（v1 會反覆在同一位置進場）。
- 「假突破收回」要求收盤在本根 K 線有利的一半（v1 只要刺穿再收回就算）。
"""
from __future__ import annotations

from bisect import bisect_right

from app.indicators import Candle, adx, atr, choppiness, ema
from app.signal import Signal

PARAMS = {
    "pivot_k": 3, "atr": 14, "touch_atr": 0.25, "sl_buffer_atr": 0.2, "max_risk_atr": 3.0,
    "min_r": 1.5, "max_hold": 60, "cooldown": 6, "lookback": 120,
    # v2：止損至少 min_risk_atr 個 ATR（太近會被正常波動洗掉）；預估來回成本超過風險 max_cost_r 不做
    "min_risk_atr": 0.75, "cost_est": 0.0014, "max_cost_r": 0.15,
    # v2：同一個關鍵位／同一條線／同一個區間只做一次（level_once 根內同價位不重複進場）
    "level_once": 60,
    # A 日線支撐阻力
    "a_daily_k": 2, "a_daily_lookback": 120,
    # B 趨勢線第三點
    "b_min_gap": 5, "b_max_age": 150,
    # C 水平二測
    "c_min_gap": 5, "c_max_gap": 60, "c_min_pullback_atr": 1.0, "c_level_tol_atr": 0.3,
    # D 圖表結構
    "d_top_tol_atr": 0.5, "d_min_gap": 5, "d_max_gap": 60, "d_break_window": 20, "d_vol_mult": 1.2,
    "d_sl_neck_atr": 0.5,
    # E 震盪區間
    "e_window": 40, "e_adx_max": 20, "e_chop_min": 55, "e_min_touches": 2, "e_edge_tol_atr": 0.5,
    # F 單邊趨勢延續
    "f_ema_fast": 50, "f_ema_slow": 200, "f_box_min": 6, "f_box_max": 20, "f_box_atr": 2.5,
}
VERSION = "r009-v2"
MODEL_NAMES = {
    "model_a": "A 日線支撐阻力", "model_b": "B 趨勢線第三點", "model_c": "C 水平二測",
    "model_d": "D 圖表結構", "model_e": "E 震盪區間", "model_f": "F 單邊趨勢延續",
}


# ------------------------------------------------------------------ 共用工具
def pivots(candles: list[Candle], k: int) -> tuple[list[tuple[int, int, float]], list[tuple[int, int, float]]]:
    """擺動高／低點：(確認的 K 線序號, 擺動點序號, 價格)。第 j 根要等到第 j+k 根收盤才確認。"""
    highs, lows = [], []
    n = len(candles)
    for j in range(k, n - k):
        h = candles[j].high
        lo = candles[j].low
        win = candles[j - k: j + k + 1]
        if h == max(c.high for c in win) and all(c.high < h for c in candles[j + 1: j + k + 1]):
            highs.append((j + k, j, h))
        if lo == min(c.low for c in win) and all(c.low > lo for c in candles[j + 1: j + k + 1]):
            lows.append((j + k, j, lo))
    return highs, lows


def known(points: list[tuple[int, int, float]], i: int, since: int) -> list[tuple[int, float]]:
    """到第 i 根為止已確認、且擺動點在 since 之後的點 → [(序號, 價格)]。"""
    end = bisect_right([p[0] for p in points], i)
    return [(j, v) for conf, j, v in points[:end] if j >= since]


def reaction(c: Candle, prev: Candle, level: float, direction: str, a: float, touch_atr: float) -> str | None:
    """有效反應判定；回傳反應類型文字或 None。"""
    body = abs(c.close - c.open)
    rng = c.high - c.low
    if rng <= 0:
        return None
    if direction == "LONG":
        if c.low > level + touch_atr * a or c.close <= level:
            return None
        wick = min(c.open, c.close) - c.low
        if wick >= 2 * body and wick >= 0.5 * rng and c.close >= c.low + 0.5 * rng:
            return "收下影線（收針）"
        if c.close > c.open and prev.close < prev.open and c.close >= prev.open and c.open <= prev.close:
            return "多頭吞沒"
        if c.low < level - 0.1 * a and c.close >= c.low + 0.5 * rng:
            return "假跌破後收回"
        return None
    if c.high < level - touch_atr * a or c.close >= level:
        return None
    wick = c.high - max(c.open, c.close)
    if wick >= 2 * body and wick >= 0.5 * rng and c.close <= c.high - 0.5 * rng:
        return "收上影線（收針）"
    if c.close < c.open and prev.close > prev.open and c.close <= prev.open and c.open >= prev.close:
        return "空頭吞沒"
    if c.high > level + 0.1 * a and c.close <= c.high - 0.5 * rng:
        return "假突破後收回"
    return None


def targets(entry: float, stop: float, direction: str, cands: list[tuple[float, str]],
            min_r: float) -> list[tuple[float, str]]:
    """候選目標（價格, 說明）→ 依距離由近到遠。最近的目標就是 TP1（手冊：前高／前低、下一個關鍵位），
    若它不到 min_r 倍風險 → 回傳空（報酬風險比不夠，本次不進場）。TP2 為更遠的下一個目標。"""
    risk = abs(entry - stop)
    sgn = 1 if direction == "LONG" else -1
    ahead = sorted(((p, why) for p, why in cands if sgn * (p - entry) > 0.1 * risk),
                   key=lambda x: sgn * (x[0] - entry))
    if not ahead or sgn * (ahead[0][0] - entry) < min_r * risk:
        return []
    out = [ahead[0]]
    for p, why in ahead[1:]:
        if sgn * (p - out[-1][0]) > 0.25 * risk:
            out.append((p, why))
            break
    return out


def make_signal(key: str, direction: str, i: int, c: Candle, stop: float, tps: list[tuple[float, str]],
                reasons: list[str], extra: dict | None = None) -> Signal:
    entry = c.close
    risk = abs(entry - stop)
    tp1 = tps[0][0]
    tp2 = tps[1][0] if len(tps) > 1 else None
    plan = "half_tp1_be_tp3" if tp2 is not None else "full_at_tp1"
    r1 = abs(tp1 - entry) / risk
    tail = [f"止損：{stop:.6g}（風險 {risk:.6g}）",
            f"TP1：{tp1:.6g}（{tps[0][1]}，{r1:.1f}R）"]
    if tp2 is not None:
        tail.append(f"TP2：{tp2:.6g}（{tps[1][1]}，{abs(tp2 - entry) / risk:.1f}R）")
        tail.append("出場：TP1 出 70% 並把止損移到進場價，其餘 30% 到 TP2")
    else:
        tail.append("出場：TP1 全部出場")
    return Signal(strategy=key, strategy_version=VERSION, direction=direction, bar_index=i,
                  bar_ts=c.ts, entry=entry, stop=stop, tp1=tp1, tp2=None, tp3=tp2, exit_plan=plan,
                  max_hold_bars=PARAMS["max_hold"], reasons=reasons + tail,
                  params={**{k: v for k, v in PARAMS.items() if not k[:2] in ("a_", "b_", "c_", "d_", "e_", "f_")
                             or k.startswith(key[-1] + "_")}, **(extra or {})})


class _Ctx:
    """共用預先計算：ATR、擺動點。"""

    def __init__(self, candles: list[Candle]):
        p = PARAMS
        self.c = candles
        self.a = atr(candles, p["atr"])
        self.ph, self.pl = pivots(candles, p["pivot_k"])

    def levels(self, i: int, direction: str, entry: float) -> list[tuple[float, str]]:
        """前高／前低（近 lookback 根的已確認擺動點）作為目標候選。"""
        since = i - PARAMS["lookback"]
        if direction == "LONG":
            return [(v, "前高") for _, v in known(self.ph, i, since) if v > entry]
        return [(v, "前低") for _, v in known(self.pl, i, since) if v < entry]


def _cooldown_filter(sigs: list[Signal]) -> list[Signal]:
    out: list[Signal] = []
    last: dict[str, int] = {}
    for s in sigs:
        if s.bar_index - last.get(s.direction, -10**9) < PARAMS["cooldown"]:
            continue
        last[s.direction] = s.bar_index
        out.append(s)
    return out


def _stop(direction: str, ref: float, a: float) -> float:
    b = PARAMS["sl_buffer_atr"] * a
    return ref - b if direction == "LONG" else ref + b


def _risk_ok(entry: float, stop: float, direction: str, a: float) -> bool:
    risk = (entry - stop) if direction == "LONG" else (stop - entry)
    return 0 < risk <= PARAMS["max_risk_atr"] * a


def _final_stop(entry: float, stop: float, direction: str, a: float) -> float | None:
    """結構止損 → 至少 min_risk_atr 個 ATR；太遠（追價）或成本占風險太大 → None（不做）。"""
    p = PARAMS
    if direction == "LONG":
        stop = min(stop, entry - p["min_risk_atr"] * a)
    else:
        stop = max(stop, entry + p["min_risk_atr"] * a)
    if not _risk_ok(entry, stop, direction, a):
        return None
    if entry * p["cost_est"] > p["max_cost_r"] * abs(entry - stop):
        return None
    return stop


class _Once:
    """同一個位置只做一次：key 在 level_once 根內出現過就跳過。"""

    def __init__(self):
        self.seen: dict = {}

    def hit(self, key, i: int) -> bool:
        last = self.seen.get(key)
        return last is not None and i - last < PARAMS["level_once"]

    def mark(self, key, i: int) -> None:
        self.seen[key] = i


# ------------------------------------------------------------------ A 日線支撐阻力
def daily_from_4h(candles: list[Candle]) -> list[tuple[int, Candle]]:
    """4H 併成 UTC 日線：(該日收完時間, 日 K)。不完整的日子（缺 K 線）也照用，但只在收完後才可見。"""
    days: dict[int, list[Candle]] = {}
    for c in candles:
        days.setdefault(c.ts // 86400, []).append(c)
    out = []
    for d in sorted(days):
        cs = days[d]
        out.append(((d + 1) * 86400, Candle(d * 86400, cs[0].open, max(x.high for x in cs),
                                             min(x.low for x in cs), cs[-1].close, sum(x.volume for x in cs))))
    return out


def detect_model_a(candles: list[Candle]) -> list[Signal]:
    """A 日線支撐阻力：4H K 線碰到「日線擺動高低點」形成的關鍵位，出現有效反應。

    關鍵位＝近 a_daily_lookback 天、已確認（右側 a_daily_k 天收完）的日線擺動高點與低點。
    做多：關鍵位在收盤價下方、本根碰到且有效反應；止損在關鍵位與反應低點較低者外側。
    目標：下一個日線阻力、4H 前高。做空對稱。"""
    p = PARAMS
    ctx = _Ctx(candles)
    daily = daily_from_4h(candles)
    d_end = [t for t, _ in daily]
    dc = [d for _, d in daily]
    dh, dl = pivots(dc, p["a_daily_k"])
    out: list[Signal] = []
    once = _Once()
    for i in range(1, len(candles)):
        a = ctx.a[i]
        if a is None:
            continue
        c, prev = candles[i], candles[i - 1]
        close_t = c.ts + 14400
        nd = bisect_right(d_end, close_t) - 1  # 最後一根已收完的日 K
        if nd < 10:
            continue
        since = nd - p["a_daily_lookback"]
        hi_lv = [v for _, v in known(dh, nd, since)]
        lo_lv = [v for _, v in known(dl, nd, since)]
        for direction, levels in (("LONG", lo_lv + hi_lv), ("SHORT", hi_lv + lo_lv)):
            for lv in levels:
                if direction == "LONG" and not (lv < c.close):
                    continue
                if direction == "SHORT" and not (lv > c.close):
                    continue
                if once.hit((direction, lv), i):
                    continue
                kind = reaction(c, prev, lv, direction, a, p["touch_atr"])
                if not kind:
                    continue
                ref = min(lv, c.low) if direction == "LONG" else max(lv, c.high)
                stop = _stop(direction, ref, a)
                stop = _final_stop(c.close, stop, direction, a)
                if stop is None:
                    continue
                opp = [(v, "下一個日線阻力") for v in hi_lv + lo_lv if v > c.close] if direction == "LONG" \
                    else [(v, "下一個日線支撐") for v in lo_lv + hi_lv if v < c.close]
                tps = targets(c.close, stop, direction, opp + ctx.levels(i, direction, c.close), p["min_r"])
                if not tps:
                    continue
                word = "支撐" if direction == "LONG" else "阻力"
                once.mark((direction, lv), i)
                out.append(make_signal("model_a", direction, i, c, stop, tps, [
                    f"關鍵位：日線{word} {lv:.6g}（近 {p['a_daily_lookback']} 天的日線擺動點）",
                    f"有效反應：{kind}，收盤 {c.close:.6g} 回到{word}{'上' if direction == 'LONG' else '下'}方"]))
                break
            else:
                continue
            break
    return _cooldown_filter(out)


# ------------------------------------------------------------------ B 趨勢線第三點
def detect_model_b(candles: list[Candle]) -> list[Signal]:
    """B 趨勢線第三點：最近兩個擺動低點（後者較高）連成上升趨勢線，第三次碰到並有效反應 → 做多。

    兩點間隔 ≥ b_min_gap 根；第二點到現在 ≥ b_min_gap 根；第一點不超過 b_max_age 根前；
    從第一點到上一根，收盤從未跌破趨勢線（線還有效）。止損在趨勢線與反應低點較低者外側。
    目標：前高、下一個關鍵位（更早的擺動高點）。下降趨勢線做空對稱。"""
    p = PARAMS
    ctx = _Ctx(candles)
    out: list[Signal] = []
    once = _Once()
    for i in range(1, len(candles)):
        a = ctx.a[i]
        if a is None:
            continue
        c, prev = candles[i], candles[i - 1]
        for direction, pts in (("LONG", ctx.pl), ("SHORT", ctx.ph)):
            kp = known(pts, i, i - p["b_max_age"])
            if len(kp) < 2:
                continue
            (j1, v1), (j2, v2) = kp[-2], kp[-1]
            if j2 - j1 < p["b_min_gap"] or i - j2 < p["b_min_gap"]:
                continue
            if (direction == "LONG" and v2 <= v1) or (direction == "SHORT" and v2 >= v1):
                continue
            if once.hit((direction, j1, j2), i):  # 同一條線只做第 3 點，不做第 4、5 點
                continue
            slope = (v2 - v1) / (j2 - j1)
            line = v1 + slope * (i - j1)
            broken = any((candles[t].close < v1 + slope * (t - j1)) if direction == "LONG"
                         else (candles[t].close > v1 + slope * (t - j1)) for t in range(j1, i))
            if broken:
                continue
            kind = reaction(c, prev, line, direction, a, p["touch_atr"])
            if not kind:
                continue
            ref = min(line, c.low) if direction == "LONG" else max(line, c.high)
            stop = _stop(direction, ref, a)
            stop = _final_stop(c.close, stop, direction, a)
            if stop is None:
                continue
            tps = targets(c.close, stop, direction, ctx.levels(i, direction, c.close), p["min_r"])
            if not tps:
                continue
            word = "上升" if direction == "LONG" else "下降"
            once.mark((direction, j1, j2), i)
            out.append(make_signal("model_b", direction, i, c, stop, tps, [
                f"趨勢線：{word}趨勢線連接第 1 點 {v1:.6g} 與第 2 點 {v2:.6g}，之後收盤未破線",
                f"第 3 點：本根碰到趨勢線 {line:.6g}，{kind}"]))
    return _cooldown_filter(out)


# ------------------------------------------------------------------ C 水平二測
def detect_model_c(candles: list[Candle]) -> list[Signal]:
    """C 水平二測：價格第二次測試同一水平（前一個擺動高／低點），受阻或假突破收回 → 反向進場。

    一測＝c_min_gap～c_max_gap 根前的已確認擺動高點 H；兩測之間價格至少回落 c_min_pullback_atr 個 ATR，
    且收盤沒站上 H＋容差（水平還有效）。二測：本根高點到達 H±c_level_tol_atr×ATR，並出現有效反應（做空）。
    止損在二測高點與 H 較高者外側。目標：前低（兩測之間的低點）、下一個關鍵位。低點做多對稱。"""
    p = PARAMS
    ctx = _Ctx(candles)
    out: list[Signal] = []
    once = _Once()
    for i in range(1, len(candles)):
        a = ctx.a[i]
        if a is None:
            continue
        c, prev = candles[i], candles[i - 1]
        done = False
        for direction, pts in (("SHORT", ctx.ph), ("LONG", ctx.pl)):
            for j, v in reversed(known(pts, i, i - p["c_max_gap"])):
                if i - j < p["c_min_gap"] or once.hit((direction, j), i):
                    continue
                between = candles[j + 1: i]
                tol = p["c_level_tol_atr"] * a
                if direction == "SHORT":
                    if any(x.close > v + tol for x in between) or v - min(x.low for x in between) < p["c_min_pullback_atr"] * a:
                        continue
                    if abs(c.high - v) > tol and not (c.high > v and c.close < v):
                        continue
                else:
                    if any(x.close < v - tol for x in between) or max(x.high for x in between) - v < p["c_min_pullback_atr"] * a:
                        continue
                    if abs(c.low - v) > tol and not (c.low < v and c.close > v):
                        continue
                kind = reaction(c, prev, v, direction, a, p["c_level_tol_atr"])
                if not kind:
                    continue
                ref = max(v, c.high) if direction == "SHORT" else min(v, c.low)
                stop = _stop(direction, ref, a)
                stop = _final_stop(c.close, stop, direction, a)
                if stop is None:
                    continue
                mid = min(x.low for x in between) if direction == "SHORT" else max(x.high for x in between)
                cands = [(mid, "兩測之間的前低" if direction == "SHORT" else "兩測之間的前高")]
                tps = targets(c.close, stop, direction, cands + ctx.levels(i, direction, c.close), p["min_r"])
                if not tps:
                    continue
                once.mark((direction, j), i)
                out.append(make_signal("model_c", direction, i, c, stop, tps, [
                    f"一測：{i - j} 根前的擺動{'高' if direction == 'SHORT' else '低'}點 {v:.6g}",
                    f"二測：本根測試同一水平，{kind}"]))
                done = True
                break
            if done:
                break
    return _cooldown_filter(out)


# ------------------------------------------------------------------ D 圖表結構
def detect_model_d(candles: list[Candle]) -> list[Signal]:
    """D 圖表結構：雙頂／雙底、頭肩頂／頭肩底；頸線被「收盤突破＋放量」確認後進場。

    雙頂：兩個擺動高點差 ≤ d_top_tol_atr×ATR、間隔 d_min_gap～d_max_gap 根；頸線＝兩頂之間最低點。
    頭肩頂：連續三個擺動高點，中間最高（高出兩肩 ≥ 0.5 ATR），兩肩差 ≤ 1 ATR；頸線＝兩個谷底較低者。
    確認：第二頂（右肩）後 d_break_window 根內，第一根收盤跌破頸線、且成交量 ≥ d_vol_mult×20 根均量。
    止損：結構失效位置＝頸線上方 d_sl_neck_atr×ATR 與突破 K 線高點較高者外側。
    目標：前低、型態高度推算（頸線 −（頂 − 頸線））。底部型態對稱。
    三角形、旗形不在 D 實作：旗形／矩形的順勢突破由 F 處理；三角形的收斂線太主觀，暫不做。"""
    p = PARAMS
    ctx = _Ctx(candles)
    vol_avg = [None] * len(candles)
    for i in range(20, len(candles)):
        vol_avg[i] = sum(x.volume for x in candles[i - 20: i]) / 20
    out: list[Signal] = []
    used: set[tuple[str, int]] = set()
    for i in range(1, len(candles)):
        a = ctx.a[i]
        if a is None or vol_avg[i] is None:
            continue
        c = candles[i]
        for direction, pts in (("SHORT", ctx.ph), ("LONG", ctx.pl)):
            kp = known(pts, i, i - p["d_max_gap"] * 2 - p["d_break_window"])
            pattern = None
            sgn = -1 if direction == "SHORT" else 1
            # 頭肩
            if len(kp) >= 3:
                (j1, v1), (j2, v2), (j3, v3) = kp[-3:]
                head_ok = (v2 - max(v1, v3) >= 0.5 * a) if direction == "SHORT" else (min(v1, v3) - v2 >= 0.5 * a)
                if head_ok and abs(v1 - v3) <= a and j3 - j1 <= 2 * p["d_max_gap"]:
                    seg1, seg2 = candles[j1:j2 + 1], candles[j2:j3 + 1]
                    if direction == "SHORT":
                        neck = min(min(x.low for x in seg1), min(x.low for x in seg2))
                    else:
                        neck = max(max(x.high for x in seg1), max(x.high for x in seg2))
                    pattern = ("頭肩頂" if direction == "SHORT" else "頭肩底", j3, v2, neck)
            # 雙頂／雙底
            if pattern is None and len(kp) >= 2:
                (j1, v1), (j2, v2) = kp[-2:]
                if abs(v1 - v2) <= p["d_top_tol_atr"] * a and p["d_min_gap"] <= j2 - j1 <= p["d_max_gap"]:
                    seg = candles[j1:j2 + 1]
                    neck = min(x.low for x in seg) if direction == "SHORT" else max(x.high for x in seg)
                    top = max(v1, v2) if direction == "SHORT" else min(v1, v2)
                    pattern = ("雙頂" if direction == "SHORT" else "雙底", j2, top, neck)
            if pattern is None:
                continue
            name, jlast, top, neck = pattern
            if (direction, jlast) in used or not (0 < i - jlast <= p["d_break_window"]):
                continue
            broke = c.close < neck if direction == "SHORT" else c.close > neck
            if not broke:
                continue
            # 必須是第一根收盤突破頸線
            if any((x.close < neck) if direction == "SHORT" else (x.close > neck) for x in candles[jlast + 1: i]):
                used.add((direction, jlast))
                continue
            if c.volume < p["d_vol_mult"] * vol_avg[i]:  # type: ignore[operator]
                continue
            used.add((direction, jlast))
            if direction == "SHORT":
                stop = max(neck + p["d_sl_neck_atr"] * a, c.high + p["sl_buffer_atr"] * a)
            else:
                stop = min(neck - p["d_sl_neck_atr"] * a, c.low - p["sl_buffer_atr"] * a)
            stop = _final_stop(c.close, stop, direction, a)
            if stop is None:
                continue
            height = abs(top - neck)
            measured = neck + sgn * height
            tps = targets(c.close, stop, direction,
                          [(measured, "型態高度推算")] + ctx.levels(i, direction, c.close), p["min_r"])
            if not tps:
                continue
            out.append(make_signal("model_d", direction, i, c, stop, tps, [
                f"結構：{name}，{'頂' if direction == 'SHORT' else '底'} {top:.6g}、頸線 {neck:.6g}",
                f"確認：收盤{'跌破' if direction == 'SHORT' else '突破'}頸線，成交量為 20 根均量的 {c.volume / vol_avg[i]:.1f} 倍"],  # type: ignore[operator]
                {"pattern": name, "break_level": neck}))
    return _cooldown_filter(out)


# ------------------------------------------------------------------ E 震盪區間
def detect_model_e(candles: list[Candle]) -> list[Signal]:
    """E 震盪區間：無明確趨勢時，在區間邊界有效反應 → 往另一邊做。

    區間＝前 e_window 根（不含本根）的最高點與最低點；成立條件：ADX ≤ e_adx_max 且 CHOP ≥ e_chop_min，
    上沿附近（e_edge_tol_atr×ATR 內）至少 e_min_touches 個擺動高點、下沿附近至少 e_min_touches 個擺動低點。
    做多：碰到下沿並有效反應；止損在下沿與反應低點較低者外側（突破後不追）。
    目標：區間中軸、對側邊界。做空對稱。"""
    p = PARAMS
    ctx = _Ctx(candles)
    adx_v = adx(candles, 14)
    chop = choppiness(candles, 14)
    out: list[Signal] = []
    w = p["e_window"]
    once = _Once()
    for i in range(w + 1, len(candles)):
        a = ctx.a[i]
        if a is None or adx_v[i - 1] is None or chop[i - 1] is None:
            continue
        if adx_v[i - 1] > p["e_adx_max"] or chop[i - 1] < p["e_chop_min"]:  # type: ignore[operator]
            continue
        win = candles[i - w: i]
        top, bot = max(x.high for x in win), min(x.low for x in win)
        tol = p["e_edge_tol_atr"] * a
        hs = [v for _, v in known(ctx.ph, i - 1, i - w)]
        ls = [v for _, v in known(ctx.pl, i - 1, i - w)]
        if sum(1 for v in hs if top - v <= tol) < p["e_min_touches"] or \
                sum(1 for v in ls if v - bot <= tol) < p["e_min_touches"]:
            continue
        c, prev = candles[i], candles[i - 1]
        mid = (top + bot) / 2
        for direction, edge in (("LONG", bot), ("SHORT", top)):
            if once.hit((direction, edge), i):
                continue
            kind = reaction(c, prev, edge, direction, a, p["touch_atr"])
            if not kind:
                continue
            ref = min(edge, c.low) if direction == "LONG" else max(edge, c.high)
            stop = _stop(direction, ref, a)
            stop = _final_stop(c.close, stop, direction, a)
            if stop is None:
                continue
            far = top if direction == "LONG" else bot
            tps = targets(c.close, stop, direction, [(mid, "區間中軸"), (far, "對側邊界")], p["min_r"])
            if not tps:
                continue
            once.mark((direction, edge), i)
            out.append(make_signal("model_e", direction, i, c, stop, tps, [
                f"區間：上沿 {top:.6g}、下沿 {bot:.6g}（近 {w} 根；ADX {adx_v[i - 1]:.0f}、震盪指數 {chop[i - 1]:.0f}）",
                f"觸及{'下沿' if direction == 'LONG' else '上沿'}，{kind}"]))
            break
    return _cooldown_filter(out)


# ------------------------------------------------------------------ F 單邊趨勢延續
def detect_model_f(candles: list[Candle]) -> list[Signal]:
    """F 單邊趨勢延續：趨勢明確，回調整理後順勢突破。

    趨勢明確（多）：EMA50 > EMA200、EMA50 比 10 根前高，且最近兩個擺動高點與兩個擺動低點都墊高。
    整理（旗形／矩形／弱勢整理）：本根之前連續 f_box_min～f_box_max 根的高低範圍 ≤ f_box_atr×ATR（取最長者）。
    突破：本根收盤站上整理區高點，且本根長度 ≤ 2 ATR（不追長 K）。
    止損：整理區低點外側。目標：下一個關鍵位（前高）、量度延伸（整理區高點＋整理前那段漲幅）。空頭對稱。"""
    p = PARAMS
    ctx = _Ctx(candles)
    closes = [c.close for c in candles]
    ef, es = ema(closes, p["f_ema_fast"]), ema(closes, p["f_ema_slow"])
    out: list[Signal] = []
    for i in range(p["f_box_max"] + 11, len(candles)):
        a = ctx.a[i]
        if a is None or ef[i] is None or es[i] is None or ef[i - 10] is None:
            continue
        c = candles[i]
        if c.high - c.low > 2 * a:
            continue
        hs = known(ctx.ph, i, i - p["lookback"])
        ls = known(ctx.pl, i, i - p["lookback"])
        if len(hs) < 2 or len(ls) < 2:
            continue
        up = ef[i] > es[i] and ef[i] > ef[i - 10] and hs[-1][1] > hs[-2][1] and ls[-1][1] > ls[-2][1]  # type: ignore[operator]
        dn = ef[i] < es[i] and ef[i] < ef[i - 10] and hs[-1][1] < hs[-2][1] and ls[-1][1] < ls[-2][1]  # type: ignore[operator]
        if not (up or dn):
            continue
        box = None
        for m in range(p["f_box_max"], p["f_box_min"] - 1, -1):
            seg = candles[i - m: i]
            bh, bl = max(x.high for x in seg), min(x.low for x in seg)
            if bh - bl <= p["f_box_atr"] * a:
                box = (m, bh, bl)
                break
        if box is None:
            continue
        m, bh, bl = box
        direction = "LONG" if up else "SHORT"
        if direction == "LONG" and not c.close > bh:
            continue
        if direction == "SHORT" and not c.close < bl:
            continue
        stop = _stop(direction, bl if direction == "LONG" else bh, a)
        stop = _final_stop(c.close, stop, direction, a)
        if stop is None:
            continue
        pre = candles[max(0, i - m - 30): i - m]
        if not pre:
            continue
        if direction == "LONG":
            leg = bh - min(x.low for x in pre)
            ext = (bh + leg, "量度延伸（整理前漲幅）")
        else:
            leg = max(x.high for x in pre) - bl
            ext = (bl - leg, "量度延伸（整理前跌幅）")
        tps = targets(c.close, stop, direction, [ext] + ctx.levels(i, direction, c.close), p["min_r"])
        if not tps:
            continue
        out.append(make_signal("model_f", direction, i, c, stop, tps, [
            f"趨勢：EMA50 {'>' if up else '<'} EMA200 且{'高低點墊高' if up else '高低點降低'}",
            f"整理：前 {m} 根在 {bl:.6g}～{bh:.6g}（≤ {p['f_box_atr']} ATR）",
            f"突破：收盤{'站上整理區高點' if up else '跌破整理區低點'}，K 線長度 ≤ 2 ATR（不追長 K）"],
            {"break_level": bh if direction == "LONG" else bl}))
    return _cooldown_filter(out)


MODELS = {"model_a": detect_model_a, "model_b": detect_model_b, "model_c": detect_model_c,
          "model_d": detect_model_d, "model_e": detect_model_e, "model_f": detect_model_f}
