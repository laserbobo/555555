"""訊號規則。每條規則只用 R004 中定義清楚、可量化的部分，並依角色分工：
方向（趨勢）／位置／進場觸發／止損（ATR 分檔）／出場。

所有判斷只用「到第 i 根為止」的已收盤 K 線，不看未來資料。
進場參考價＝訊號 K 線收盤價（24 小時市場中約等於下一根開盤價）。
"""
from __future__ import annotations

from app.indicators import Candle, adx, atr, choppiness, ema, macd_hist, stoch_rsi, supertrend
from app.signal import Signal  # noqa: F401（其他模組從這裡匯入）


def atr_tier_stop(c: Candle, atr_value: float, direction: str) -> tuple[float | None, str]:
    """R004 ② ATR 分檔：訊號 K 線長度 <1 ATR → 1 倍；1–2 ATR → 2 倍；>2 ATR → 不進場。"""
    rng = c.high - c.low
    if rng < atr_value:
        mult, label = 1.0, "K 線長度 < 1 ATR，止損放 1 ATR"
    elif rng <= 2 * atr_value:
        mult, label = 2.0, "K 線長度 1–2 ATR，止損放 2 ATR"
    else:
        return None, "K 線長度 > 2 ATR，波動過大，本次不進場"
    if direction == "LONG":
        return c.low - mult * atr_value, label
    return c.high + mult * atr_value, label


# ------------------------------------------------------------------ S2 Vegas
VEGAS_PARAMS = {"fast": 12, "tunnel": (144, 169), "trend": (576, 676), "atr": 14,
                "max_entries_per_trend": 2, "tp_r": (1.0, 2.0, 3.0), "max_hold_bars": 60}


def detect_vegas(candles: list[Candle]) -> list[Signal]:
    """Vegas 隧道回踩（R004 ③，方向＋位置；止損用 ② ATR 分檔）。

    多頭排列：隧道（EMA144/169）整體在大方向線（EMA576/676）之上，且 EMA12 在隧道之上。
    觸發：K 線最低價回到隧道上緣以下，但收盤站回隧道上緣之上（回踩不破）。
    同一段趨勢最多進場 2 次。空頭完全對稱。
    出場：1R 出 70%、止損移到進場價，其餘 30% 在 3R 或保本或 60 根 K 線到期時出場。
    """
    p = VEGAS_PARAMS
    closes = [c.close for c in candles]
    e12 = ema(closes, p["fast"])
    e144, e169 = ema(closes, p["tunnel"][0]), ema(closes, p["tunnel"][1])
    e576, e676 = ema(closes, p["trend"][0]), ema(closes, p["trend"][1])
    a = atr(candles, p["atr"])
    out: list[Signal] = []
    regime_prev = None
    entries_in_regime = 0
    for i, c in enumerate(candles):
        vals = (e12[i], e144[i], e169[i], e576[i], e676[i], a[i])
        if any(v is None for v in vals):
            continue
        f, t1, t2, b1, b2, av = vals  # type: ignore[misc]
        t_hi, t_lo, b_hi, b_lo = max(t1, t2), min(t1, t2), max(b1, b2), min(b1, b2)
        if t_lo > b_hi and f > t_hi:
            regime = "LONG"
        elif t_hi < b_lo and f < t_lo:
            regime = "SHORT"
        else:
            regime = None
        if regime != regime_prev:
            entries_in_regime = 0
            regime_prev = regime
        if regime is None or entries_in_regime >= p["max_entries_per_trend"]:
            continue
        if regime == "LONG":
            touched = c.low <= t_hi and c.close > t_hi
        else:
            touched = c.high >= t_lo and c.close < t_lo
        if not touched:
            continue
        stop, stop_note = atr_tier_stop(c, av, regime)
        if stop is None:
            continue
        entry = c.close
        risk = abs(entry - stop)
        if risk <= 0:
            continue
        sign = 1 if regime == "LONG" else -1
        tps = [entry + sign * r * risk for r in p["tp_r"]]
        entries_in_regime += 1
        word = "多頭" if regime == "LONG" else "空頭"
        out.append(Signal(
            strategy="vegas", strategy_version="vegas-pullback-v1", direction=regime,
            bar_index=i, bar_ts=c.ts, entry=entry, stop=stop,
            tp1=tps[0], tp2=tps[1], tp3=tps[2], exit_plan="half_tp1_be_tp3",
            max_hold_bars=p["max_hold_bars"],
            reasons=[f"方向：Vegas {word}排列（隧道 EMA144/169 在大方向線 EMA576/676 之"
                     f"{'上' if regime == 'LONG' else '下'}，EMA12 在隧道之{'上' if regime == 'LONG' else '下'}）",
                     f"位置：價格回踩隧道後收盤{'站回' if regime == 'LONG' else '跌回'}隧道"
                     f"{'上緣之上' if regime == 'LONG' else '下緣之下'}（本段趨勢第 {entries_in_regime} 次）",
                     f"止損：{stop_note}（ATR14 = {av:.6g}）",
                     "出場：1R 出 70% 並將止損移到進場價，其餘 30% 在 3R、保本或 60 根 K 線到期時出場"],
            params={**p, "tunnel": list(p["tunnel"]), "trend": list(p["trend"]),
                    "tp_r": list(p["tp_r"])}))
    return out


# ------------------------------------------------------------------ S1 MACD
MACD_PARAMS = {"fast": 12, "slow": 26, "signal": 9, "atr": 14, "lookback": 80,
               "swing": 3, "shrink_ratio": 0.8, "min_troughs": 2, "tp_r": 1.1,
               "max_hold_bars": 30}


def _extreme_points(h: list[float | None], sign: int, swing: int) -> list[int]:
    """柱狀圖在零軸下（sign=-1）的波谷或零軸上（sign=+1）的波峰；需為前後 swing 根內的極值。
    呼叫端只使用 x + swing 早於判斷時點的點，因此不會用到未來資料。"""
    pts = []
    for x in range(swing, len(h) - swing):
        v = h[x]
        if v is None or v * sign <= 0:
            continue
        window = h[x - swing: x + swing + 1]
        if any(w is None for w in window):
            continue
        if (sign < 0 and v == min(window)) or (sign > 0 and v == max(window)):  # type: ignore[type-var]
            pts.append(x)
    return pts


def detect_macd_divergence(candles: list[Candle]) -> list[Signal]:
    """MACD 柱背離（R004 ①，進場；止損＝確認 K 線極值 ∓ 1 ATR；1.1R 全部出場）。

    底背離：零軸下柱狀圖出現波谷 T0，之後連續兩根柱子縮短（第 2 根收盤才確認）。
    與前一個波谷 T1 比較：價格低點更低，且柱子深度明顯變淺（|T0| ≤ 0.8 × |T1|）＝雙背離；
    再往前一個波谷 T2 也符合＝三背離。只和「緊鄰的前一個波谷」比較，避免挑選。
    頂背離完全對稱。0.8 的「明顯」門檻為本專案的量化定義（原文未量化）。
    """
    p = MACD_PARAMS
    closes = [c.close for c in candles]
    h = macd_hist(closes, p["fast"], p["slow"], p["signal"])
    a = atr(candles, p["atr"])
    out: list[Signal] = []
    import bisect
    extremes = {-1: _extreme_points(h, -1, p["swing"]), 1: _extreme_points(h, 1, p["swing"])}
    for i in range(len(candles)):
        t0 = i - 2
        if t0 < p["swing"] + 1 or a[i] is None:
            continue
        h0, h1, h2 = h[t0], h[t0 + 1], h[t0 + 2]
        if h0 is None or h1 is None or h2 is None:
            continue
        for direction, sign in (("LONG", -1), ("SHORT", 1)):
            if h0 * sign <= 0:
                continue
            # T0 為極值，之後兩根逐步縮短
            prev = h[t0 - 1]
            if prev is None or abs(prev) > abs(h0):
                continue
            if not (abs(h1) < abs(h0) and abs(h2) < abs(h1)):
                continue
            ext = extremes[sign]
            lo_i = bisect.bisect_left(ext, t0 - p["lookback"])
            hi_i = bisect.bisect_left(ext, t0 - p["swing"])
            pts = ext[lo_i:hi_i]
            chain = [t0]

            def price_ext(x: int) -> float:
                seg = candles[max(0, x - 2): x + 3]
                return min(b.low for b in seg) if sign < 0 else max(b.high for b in seg)

            for x in reversed(pts):
                last = chain[-1]
                if x >= last:
                    continue
                deeper_price = price_ext(last) < price_ext(x) if sign < 0 \
                    else price_ext(last) > price_ext(x)
                shallower = abs(h[last]) <= p["shrink_ratio"] * abs(h[x])  # type: ignore[arg-type]
                if deeper_price and shallower:
                    chain.append(x)
                    if len(chain) == 3:
                        break
                else:
                    break  # 只比緊鄰的前一個波谷／波峰
            if len(chain) < p["min_troughs"]:
                continue
            c = candles[i]
            av = a[i]
            entry = c.close
            stop = c.low - av if direction == "LONG" else c.high + av  # type: ignore[operator]
            risk = abs(entry - stop)
            if risk <= 0:
                continue
            s = 1 if direction == "LONG" else -1
            kind = "三背離" if len(chain) == 3 else "雙背離"
            word = "底" if direction == "LONG" else "頂"
            out.append(Signal(
                strategy="macd_div", strategy_version="macd-div-v1", direction=direction,
                bar_index=i, bar_ts=c.ts, entry=entry, stop=stop,
                tp1=entry + s * p["tp_r"] * risk, tp2=None, tp3=None,
                exit_plan="full_at_tp1", max_hold_bars=p["max_hold_bars"],
                reasons=[f"進場：MACD 柱{word}{kind}（價格創新{'低' if s > 0 else '高'}，"
                         f"柱子一次比一次{'淺' if s > 0 else '矮'}，每次至少縮小 20%）",
                         "確認：波谷後第 2 根縮短的柱子收盤才確認",
                         f"止損：確認 K 線{'最低' if s > 0 else '最高'}點 {'−' if s > 0 else '+'} 1 ATR（ATR14 = {av:.6g}）",
                         "出場：1.1R 全部出場"],
                params={**p, "divergence_count": len(chain)}))
    return out


# ------------------------------------------------------------------ S2b Vegas＋量能出場
VEGAS_VOL_PARAMS = {"vol_mult": 3.0, "vol_avg": 20, "grace_bars": 6, "max_hold_bars": 180}


def vegas_exit_flags(candles: list[Candle]) -> tuple[list[bool], list[bool]]:
    """R004 ③ 跌破隧道的出場規則（多單；空單對稱）：
    收盤跌破隧道下緣時，若該根成交量 ≥ 前 20 根均量 3 倍 → 當根收盤出場；
    否則給 6 根 K 線（4H 約 24 小時）寬限，期間收不回隧道上緣之上 → 第 6 根收盤出場。"""
    p = {**VEGAS_PARAMS, **VEGAS_VOL_PARAMS}
    closes = [c.close for c in candles]
    e144, e169 = ema(closes, 144), ema(closes, 169)
    n = len(candles)
    long_f, short_f = [False] * n, [False] * n
    since_l = since_s = None
    for i, c in enumerate(candles):
        if e144[i] is None or e169[i] is None:
            continue
        t_hi, t_lo = max(e144[i], e169[i]), min(e144[i], e169[i])  # type: ignore[type-var]
        prev = candles[max(0, i - p["vol_avg"]): i]
        avg_v = sum(x.volume for x in prev) / len(prev) if prev else 0
        big = avg_v > 0 and c.volume >= p["vol_mult"] * avg_v
        # 多單
        if c.close < t_lo:
            if big:
                long_f[i] = True
            since_l = i if since_l is None else since_l
        elif c.close > t_hi:
            since_l = None
        if since_l is not None and i - since_l >= p["grace_bars"]:
            long_f[i] = True
        # 空單
        if c.close > t_hi:
            if big:
                short_f[i] = True
            since_s = i if since_s is None else since_s
        elif c.close < t_lo:
            since_s = None
        if since_s is not None and i - since_s >= p["grace_bars"]:
            short_f[i] = True
    return long_f, short_f


TIGHT_VEGAS_ATR = 0.5       # Vegas＋量能：止損在訊號 K 線外 0.5 ATR
TIGHT_ST_ATR = 1.5          # 超級趨勢：止損最多 1.5 ATR（ATR14）


def detect_vegas_vol(candles: list[Candle]) -> list[Signal]:
    """與 Vegas 隧道回踩同樣的進場與 ATR 止損；出場改為 R004 原文：1R 出一半並保本，
    其餘依「跌破隧道＋成交量」規則出場（不設固定 3R）。"""
    out = []
    a14 = atr(candles, 14)
    for s in detect_vegas(candles):
        s.strategy, s.strategy_version = "vegas_vol", "vegas-vol-exit-v2"
        # v2（使用者 2026-12-09 依止損方案對照採用）：止損改為訊號 K 線高低點外 0.5 ATR（原 1–2 ATR），TP1 仍為 1R
        av = a14[s.bar_index]
        if av:
            c = candles[s.bar_index]
            sgn = 1 if s.direction == "LONG" else -1
            new = c.low - TIGHT_VEGAS_ATR * av if sgn > 0 else c.high + TIGHT_VEGAS_ATR * av
            if 0 < sgn * (s.entry - new) < sgn * (s.entry - s.stop):
                s.stop = new
                s.tp1 = s.entry + sgn * abs(s.entry - new)
                s.reasons = [r if not r.startswith("止損") else f"止損：訊號 K 線{'低' if sgn > 0 else '高'}點外 {TIGHT_VEGAS_ATR} ATR（{new:.6g}）" for r in s.reasons]
        s.exit_plan, s.max_hold_bars, s.tp2, s.tp3 = "half_tp1_trail", VEGAS_VOL_PARAMS["max_hold_bars"], None, None
        s.reasons[-1] = ("出場：1R 出一半並將止損移到進場價；其餘在收盤跌破隧道時出場——"
                         "爆量（≥ 前 20 根均量 3 倍）立即出場，否則給 6 根 K 線收回隧道")
        s.params = {**s.params, **VEGAS_VOL_PARAMS}
        out.append(s)
    return out


# ------------------------------------------------------------------ S4 超級趨勢＋震盪過濾
ST_PARAMS = {"atr": 10, "mult": 2.5, "chop_len": 14, "chop_max": 61.8, "max_hold_bars": 180}


def supertrend_exit_flags(candles: list[Candle]) -> tuple[list[bool], list[bool]]:
    _, d = supertrend(candles, ST_PARAMS["atr"], ST_PARAMS["mult"])
    return [x == -1 for x in d], [x == 1 for x in d]


def detect_supertrend(candles: list[Candle]) -> list[Signal]:
    """超級趨勢（R004 ⑤，方向＋移動止損；震盪過濾用標準 CHOP 指數代替原文未公開的指標）。

    做多：超級趨勢線剛翻到價格下方（方向由空轉多），該根為陽線，且 CHOP ≤ 61.8（非震盪）。
    止損：超級趨勢線；1R 出一半並保本，其餘在收盤跌破超級趨勢線（翻空）時出場。空單對稱。
    原文的「AI 顏色」為黑箱，不採用。"""
    p = ST_PARAMS
    line, d = supertrend(candles, p["atr"], p["mult"])
    chop = choppiness(candles, p["chop_len"])
    a14 = atr(candles, 14)
    out: list[Signal] = []
    for i in range(1, len(candles)):
        if line[i] is None or chop[i] is None or d[i - 1] == 0 or d[i] == d[i - 1]:
            continue
        c = candles[i]
        direction = "LONG" if d[i] == 1 else "SHORT"
        if (direction == "LONG" and c.close <= c.open) or (direction == "SHORT" and c.close >= c.open):
            continue
        if chop[i] > p["chop_max"]:  # type: ignore[operator]
            continue
        entry, stop = c.close, line[i]
        risk = abs(entry - stop)  # type: ignore[operator]
        if risk <= 0 or (direction == "LONG" and stop >= entry) or (direction == "SHORT" and stop <= entry):  # type: ignore[operator]
            continue
        sgn = 1 if direction == "LONG" else -1
        # v2（使用者 2026-12-09 依止損方案對照採用）：止損最多 1.5 ATR，超級趨勢線更近就用線
        if a14[i] and risk > TIGHT_ST_ATR * a14[i]:  # type: ignore[operator]
            stop = entry - sgn * TIGHT_ST_ATR * a14[i]  # type: ignore[operator]
            risk = abs(entry - stop)
        out.append(Signal(
            strategy="supertrend", strategy_version="supertrend-chop-v2", direction=direction,
            bar_index=i, bar_ts=c.ts, entry=entry, stop=stop, tp1=entry + sgn * risk,  # type: ignore[arg-type]
            tp2=None, tp3=None, exit_plan="half_tp1_trail", max_hold_bars=p["max_hold_bars"],
            reasons=[f"方向：超級趨勢（ATR10×2.5）剛翻{'多' if sgn > 0 else '空'}，且本根為{'陽' if sgn > 0 else '陰'}線",
                     f"過濾：震盪指數 CHOP = {chop[i]:.1f}（≤ 61.8，非震盪）",
                     f"止損：{stop:.6g}（超級趨勢線，最多 {TIGHT_ST_ATR} ATR）",
                     "出場：1R 出一半並保本，其餘在收盤穿越超級趨勢線時出場"],
            params=dict(p)))
    return out


# ------------------------------------------------------------------ S3 ADX＋StochRSI（1 小時）
ADX_PARAMS = {"adx": 14, "adx_min": 50, "htf_ema": 200, "htf_bars": 4, "k_max": 20,
              "atr": 14, "tp_r": (1.0, 2.0), "max_hold_bars": 72}


def detect_adx_stochrsi(candles: list[Candle]) -> list[Signal]:
    """ADX 強趨勢回調（R004 ④，用於 1 小時 K 線）。

    做多：價格在 4 小時 EMA200 之上（只用已收盤的 4 小時 K 線），ADX ≥ 50（標準 Wilder 算法，
    原文的社群版數值可能不同），隨機 RSI 在 20 以下金叉 → 收盤進場。
    止損：ATR 分檔（原文未定義）；1R 出 70% 並保本，其餘 30% 在 2R 出場。空單對稱（EMA200 之下、80 以上死叉）。"""
    p = ADX_PARAMS
    closes = [c.close for c in candles]
    a_dx = adx(candles, p["adx"])
    k, d = stoch_rsi(closes)
    a = atr(candles, p["atr"])
    # 4 小時 EMA200：每 4 根 1 小時 K 線組成一根，只在完整收盤後更新
    htf_close: list[float] = []
    htf_ema_at: list[float | None] = [None] * len(candles)
    ema_val = None
    kf = 2 / (p["htf_ema"] + 1)
    for i, c in enumerate(candles):
        if (c.ts + 3600) % (3600 * p["htf_bars"]) == 0:
            htf_close.append(c.close)
            if len(htf_close) == p["htf_ema"]:
                ema_val = sum(htf_close) / p["htf_ema"]
            elif len(htf_close) > p["htf_ema"]:
                ema_val = c.close * kf + ema_val * (1 - kf)  # type: ignore[operator]
        htf_ema_at[i] = ema_val
    out: list[Signal] = []
    for i in range(1, len(candles)):
        vals = (a_dx[i], k[i], d[i], k[i - 1], d[i - 1], a[i], htf_ema_at[i])
        if any(v is None for v in vals):
            continue
        adx_v, k0, d0, k1, d1, av, h = vals  # type: ignore[misc]
        c = candles[i]
        if adx_v < p["adx_min"]:
            continue
        if c.close > h and k1 <= d1 and k0 > d0 and min(k0, k1) < p["k_max"]:
            direction = "LONG"
        elif c.close < h and k1 >= d1 and k0 < d0 and max(k0, k1) > 100 - p["k_max"]:
            direction = "SHORT"
        else:
            continue
        stop, note = atr_tier_stop(c, av, direction)
        if stop is None:
            continue
        entry = c.close
        risk = abs(entry - stop)
        sgn = 1 if direction == "LONG" else -1
        out.append(Signal(
            strategy="adx_stochrsi", strategy_version="adx-stochrsi-v1", direction=direction,
            bar_index=i, bar_ts=c.ts, entry=entry, stop=stop, tp1=entry + sgn * risk,
            tp2=None, tp3=entry + sgn * 2 * risk, exit_plan="half_tp1_be_tp3",
            max_hold_bars=p["max_hold_bars"],
            reasons=[f"方向：價格在 4 小時 EMA200 之{'上' if sgn > 0 else '下'}，ADX = {adx_v:.1f}（≥ 50，強趨勢）",
                     f"進場：隨機 RSI 在{'超賣 20 以下金叉' if sgn > 0 else '超買 80 以上死叉'}（回調結束）",
                     f"止損：{note}",
                     "出場：1R 出 70% 並保本，其餘 30% 在 2R 出場"],
            params={**p, "tp_r": list(p["tp_r"])}))
    return out


# ------------------------------------------------------------------ UT Bot 快慢線（R024，I-058）
UTBOT_PARAMS = {"atr": 10, "fast": 2.0, "slow": 3.0, "stop_atr": 14, "tp_r": 1.1, "max_hold_bars": 30}
UTBOT_MARKETS = frozenset({"NEAR", "ETH", "AAVE"})   # 使用者 2026-12-31：只有這三個主幣開（訊號、通知、模擬單、實單）


def utbot_trail(candles: list[Candle], atrs: list[float | None], key: float) -> list[float]:
    """UT Bot 的 ATR 追蹤止損線：同側時只往有利方向移動，收盤穿越後換邊重新起算。"""
    line = [0.0] * len(candles)
    for i in range(1, len(candles)):
        c, pc, prev, d = candles[i].close, candles[i - 1].close, line[i - 1], key * (atrs[i] or 0.0)
        if c > prev and pc > prev:
            line[i] = max(prev, c - d)
        elif c < prev and pc < prev:
            line[i] = min(prev, c + d)
        else:
            line[i] = c - d if c > prev else c + d
    return line


def detect_utbot(candles: list[Candle]) -> list[Signal]:
    """UT Bot 快慢線：收盤穿越快線（2 × ATR10），且收盤在慢線（3 × ATR10）的同一側才進場。
    止損＝訊號 K 線極值外 1 × ATR14；1.1R 全部出場；最多持有 30 根。"""
    p = UTBOT_PARAMS
    a10, a14 = atr(candles, p["atr"]), atr(candles, p["stop_atr"])
    fast, slow = utbot_trail(candles, a10, p["fast"]), utbot_trail(candles, a10, p["slow"])
    out: list[Signal] = []
    for i in range(1, len(candles)):
        c, pc, av = candles[i], candles[i - 1].close, a14[i]
        if av is None or a10[i] is None:
            continue
        if c.close > fast[i] and pc <= fast[i - 1] and c.close > slow[i]:
            s = 1
        elif c.close < fast[i] and pc >= fast[i - 1] and c.close <= slow[i]:
            s = -1
        else:
            continue
        stop = c.low - av if s > 0 else c.high + av
        risk = abs(c.close - stop)
        if risk <= 0:
            continue
        out.append(Signal(
            strategy="utbot", strategy_version="utbot-v1", direction="LONG" if s > 0 else "SHORT",
            bar_index=i, bar_ts=c.ts, entry=c.close, stop=stop,
            tp1=c.close + s * p["tp_r"] * risk, tp2=None, tp3=None,
            exit_plan="full_at_tp1", max_hold_bars=p["max_hold_bars"],
            reasons=[f"方向：收盤在 UT Bot 慢線（3 × ATR10）{'上方，偏多' if s > 0 else '下方，偏空'}",
                     f"進場：收盤{'站上' if s > 0 else '跌破'} UT Bot 快線（2 × ATR10）",
                     f"止損：訊號 K 線{'最低' if s > 0 else '最高'}點 {'−' if s > 0 else '+'} 1 ATR（ATR14 = {av:.6g}）",
                     "出場：1.1R 全部出場"],
            params=dict(p)))
    return out


# ------------------------------------------------------------------ 五柱共振調整版（R026，I-059）
FIVE_BAR_PARAMS = {"stop_atr": 3.0, "tp_r": 1.5, "max_hold_bars": 18}
# v0.4.176 在 LINK、ETH 開過；使用者 2027-01-03（TPE）「這個策略幫我拿掉好了」：沒有任何幣開，偵測程式留著給還沒出場的單與測試用
FIVE_BAR_MARKETS: frozenset = frozenset()
FIVE_BAR_TFS = (("15 分", 900), ("30 分", 1800), ("1 小時", 3600), ("4 小時", 14400), ("日線", 86400))
FIVE_BAR_MIN_15M, FIVE_BAR_MIN_1D = 1200, 250   # 1H／日線 MACD 需要足夠暖機


def _macd_pair(closes: list[float]) -> tuple[float, float] | None:
    """最後一根與前一根的 MACD(12,26,9) 柱體。"""
    h = macd_hist(closes)
    return (h[-1], h[-2]) if len(h) > 1 and h[-1] is not None and h[-2] is not None else None  # type: ignore[return-value]


def five_bar_state(c4: list[Candle], m15: list[Candle], d1: list[Candle], t: int) -> int | None:
    """t（某根 4H 收盤）當下五個週期的方向：全部金叉且柱體都在往上＝1；全部死叉且都在往下＝−1；其他 0；資料不足 None。
    日線用進行中那根（收盤價＝當下價格），其餘週期在 4H 收盤時都剛好收完，只用 t 之前看得到的資料。"""
    small = [c for c in m15 if c.ts + 900 <= t]
    days = [c for c in d1 if c.ts + 86400 <= t]
    big = [c for c in c4 if c.ts + 14400 <= t]
    if (len(small) < FIVE_BAR_MIN_15M or len(days) < FIVE_BAR_MIN_1D or not big or small[-1].ts + 900 != t
            or big[-1].ts + 14400 != t or days[-1].ts != t // 86400 * 86400 - 86400
            or small[-1].ts - small[0].ts != (len(small) - 1) * 900):
        return None
    closes = [[c.close for c in small if (c.ts + 900) % sec == 0] for sec in (900, 1800, 3600)]
    closes.append([c.close for c in big])
    closes.append([c.close for c in days] + ([] if t % 86400 == 0 else [big[-1].close]))
    pairs = [_macd_pair(x) for x in closes]
    if any(p is None for p in pairs):
        return None
    for s in (1, -1):
        if all(h * s > 0 and (h - p) * s > 0 for h, p in pairs):  # type: ignore[misc]
            return s
    return 0


def detect_five_bar(candles: list[Candle], m15: list[Candle] | None = None,
                    d1: list[Candle] | None = None) -> list[Signal]:
    """五柱共振調整版：只看最新一根 4H 收盤。五週期同向且都在加強（上一根 4H 收盤時還不成立），
    且近 24 小時成交額高於近 7 天平均。止損 3 × ATR14、1.5R 全部出場、最多 18 根 4H（3 天）。
    需要 15 分與日線 K 線，由引擎另外抓來傳入；沒有就不判斷（所以也沒有歷史回測紀錄）。"""
    if not m15 or not d1 or len(candles) < 2:
        return []
    p, i, c = FIVE_BAR_PARAMS, len(candles) - 1, candles[-1]
    t = c.ts + 14400
    now, before = five_bar_state(candles, m15, d1, t), five_bar_state(candles, m15, d1, t - 14400)
    if not now or before is None or before == now:
        return []
    amount = [x.volume * (x.high + x.low + x.close) / 3 for x in m15 if x.ts + 900 <= t][-672:]
    day, week = sum(amount[-96:]) / 96, sum(amount) / len(amount)
    av = atr(candles, 14)[i]
    if day <= week or not av:
        return []
    risk = p["stop_atr"] * av
    return [Signal(
        strategy="five_bar", strategy_version="five_bar-v1", direction="LONG" if now > 0 else "SHORT",
        bar_index=i, bar_ts=c.ts, entry=c.close, stop=c.close - now * risk,
        tp1=c.close + now * p["tp_r"] * risk, tp2=None, tp3=None,
        exit_plan="full_at_tp1", max_hold_bars=p["max_hold_bars"],
        reasons=[f"方向：15 分、30 分、1 小時、4 小時、日線 MACD 全部{'金叉' if now > 0 else '死叉'}，柱體都在{'往上' if now > 0 else '往下'}",
                 f"量能：近 24 小時成交額是 7 天平均的 {day / week:.2f} 倍",
                 f"止損：進場價 {'−' if now > 0 else '+'} 3 ATR（ATR14 = {av:.6g}）",
                 "出場：1.5R 全部出場，最多持有 3 天"],
        params=dict(p))]


STRATEGIES = {"vegas": detect_vegas, "macd_div": detect_macd_divergence,
              "vegas_vol": detect_vegas_vol, "supertrend": detect_supertrend, "utbot": detect_utbot,
              "five_bar": detect_five_bar}
STRATEGY_NAMES = {"vegas": "Vegas 隧道回踩", "macd_div": "MACD 柱背離",
                  "vegas_vol": "Vegas＋量能出場", "supertrend": "超級趨勢＋震盪過濾",
                  "utbot": "UT Bot 快慢線", "five_bar": "五柱共振",
                  "adx_stochrsi": "ADX＋隨機 RSI（1H）"}
EXIT_FLAGS = {"vegas_vol": vegas_exit_flags, "supertrend": supertrend_exit_flags}


def macd_reversal_flags(candles: list[Candle]) -> tuple[list[bool], list[bool]]:
    """MACD 反轉（只用於 TP1 出場比例回測對照）：多單在柱狀圖由正翻負那根收盤出場，空單在由負翻正那根出場。
    背離進場時柱子還在另一側，所以要先翻到順向、再翻回來才算反轉。"""
    h = macd_hist([c.close for c in candles], MACD_PARAMS["fast"], MACD_PARAMS["slow"], MACD_PARAMS["signal"])
    n = len(candles)
    lf, sf = [False] * n, [False] * n
    for i in range(1, n):
        if h[i] is None or h[i - 1] is None:
            continue
        lf[i] = h[i - 1] >= 0 > h[i]
        sf[i] = h[i - 1] <= 0 < h[i]
    return lf, sf


# TP1 出場比例對照（只回測）：剩下部位「等反轉」用哪個出場訊號。
# 有自己出場規則的（Vegas＋量能、超級趨勢）用原規則；MACD 用柱狀圖翻向；F 用超級趨勢翻向（趨勢延續型）。
REVERSAL_FLAGS = {**EXIT_FLAGS, "macd_div": macd_reversal_flags, "model_f": supertrend_exit_flags}
REVERSAL_NAMES = {"vegas_vol": "跌破／升破隧道（原出場規則）", "supertrend": "收盤穿越超級趨勢線（原出場規則）",
                  "macd_div": "MACD 柱狀圖翻向", "model_f": "超級趨勢翻向"}
# 回測用：策略 → 週期（ADX 策略只在 1 小時回測，暫不上線）
BACKTEST_PLAN = [("vegas", "4h"), ("vegas_vol", "4h"), ("macd_div", "4h"), ("macd_div", "1d"),
                 ("supertrend", "4h"), ("adx_stochrsi", "1h")]
ALL_DETECTORS = {**STRATEGIES, "adx_stochrsi": detect_adx_stochrsi}

# 使用者的六大交易模型（R009，app/models.py）：與其他策略同樣即時偵測、同樣回測驗證
from app.models import MODEL_NAMES, MODELS  # noqa: E402

STRATEGIES.update(MODELS)
STRATEGY_NAMES.update(MODEL_NAMES)
ALL_DETECTORS.update(MODELS)
BACKTEST_PLAN += [(k, "4h") for k in MODELS]

# 已淘汰（使用者依真實回測決定移除）：不偵測、不開模擬單、不回測、不通知、不顯示。
# 程式碼保留在原處；結果與原因記在 docs/knowledge/references/
#   vegas（2026-12-09 滾動檢驗未通過，且是 Vegas＋量能出場的子集）、model_e（10 筆、虧損）
#   model_a／b／c（2026-12-09 長歷史滾動檢驗再次未通過，永久淘汰）
#   adx_stochrsi、model_d（2026-12-09 使用者只留 Vegas＋量能、超級趨勢、F、MACD 四個）
RETIRED = {"vegas", "model_e", "model_a", "model_b", "model_c", "adx_stochrsi", "model_d", "chan", "chan_1h"}
# 實驗（只回測）：目前沒有
# 纏論點位預判（R003 trend-workbench 改寫）：2026-12-09 回測 4H 2535 筆 −104,610 U、1H 4776 筆 −69,180 U，
# 使用者決定移除（程式已刪，結果與原因記在 docs/knowledge/references/R003-trend-workbench.md）。名稱留著讓舊報告可辨識。
STRATEGY_NAMES.update({"chan": "纏論點位預判", "chan_1h": "纏論點位預判（1H）"})
EXPERIMENTAL: set = set()
for _k in RETIRED | EXPERIMENTAL:
    STRATEGIES.pop(_k, None)
# 1 小時即時策略（使用者 2026-12-09 要求所有剩下的策略都即時通知）
LIVE_1H: dict = {}   # ADX＋隨機 RSI（1H）已於 2026-12-09 移除
BACKTEST_PLAN[:] = [(k, tf) for k, tf in BACKTEST_PLAN if k not in RETIRED and (k, tf) != ("macd_div", "1d")]
MAIN_TF = {k: tf for k, tf in BACKTEST_PLAN}
ACTIVE_NAMES = {k: v for k, v in STRATEGY_NAMES.items() if k not in RETIRED}
# 使用者 2026-12-09：這四個策略都開模擬單（不論回測是否通過；驗證結果仍照實標示）
PAPER_STRATEGIES = {"vegas_vol", "supertrend", "model_f", "macd_div", "utbot", "five_bar"}
# 使用者 2026-12-22：雷達小幣（kind=radar）不做這些策略——不產生新訊號，所以也沒有模擬單、通知、自動下單；
# 已經開的單照常追蹤到出場。主幣與自選幣不受影響。
# 使用者 2026-12-31（TPE）：雷達小幣也停 Vegas＋量能（套實單限制的回測與已結束的模擬單都虧）。
# 同日稍晚「都停掉吧」：F、超級趨勢也停，雷達小幣不再有任何策略。
# v0.4.165（使用者 2026-12-31「只做空、4/4、限制都留 小幣這樣回歸上線好了」）：只恢復 Vegas＋量能，而且只做空、
# 多周期共振 4/4，並通過小幣實單的全部限制；訊號、模擬單、通知、實單同一組條件（見 radar_rule_reason、Trader.radar_gate）。
RADAR_OFF_STRATEGIES = {"macd_div", "model_f", "supertrend", "utbot", "five_bar"}
RADAR_STRATEGY, RADAR_DIRECTION, RADAR_MIN_MTF = "vegas_vol", "SHORT", 4
# 雷達小幣停用策略中，已結束的舊紀錄也要隱藏的；Vegas＋量能的舊紀錄與損益保留顯示（使用者沒有要求隱藏）
RADAR_HIDDEN_STRATEGIES = {"macd_div"}
# 使用者 2026-12-26：主幣（kind=core）不再用這些策略，做法同上；自選幣照做。
# 使用者 2026-12-31（v0.4.166「好 停掉」）：超級趨勢、F 也停，主幣只剩 MACD 柱背離。
# 使用者 2027-01-03（v0.4.177）：五柱共振也停。
CORE_OFF_STRATEGIES = {"vegas_vol", "supertrend", "model_f", "five_bar"}
# 主幣、雷達小幣都停用的策略：網頁的策略清單、通知勾選不再列出（回測區塊看 CORE_OFF_STRATEGIES；名稱留著給還沒出場的單）
STOPPED_STRATEGIES = CORE_OFF_STRATEGIES & RADAR_OFF_STRATEGIES


def radar_rule_reason(sig: dict) -> str | None:
    """雷達小幣的基本規則（寫死，不讀 .env，舊設定蓋不掉）：只做 Vegas＋量能、只做空。符合回 None。"""
    if sig.get("strategy") != RADAR_STRATEGY:
        return "雷達小幣只做 Vegas＋量能出場"
    if sig.get("direction") != RADAR_DIRECTION:
        return "雷達小幣只做空"
    return None


# 只在指定主幣開的策略（訊號、通知、模擬單、實單），寫死不讀 .env
COIN_STRATEGIES = {"utbot": UTBOT_MARKETS, "five_bar": FIVE_BAR_MARKETS}


def off_strategies(kind: str, key: str) -> set:
    """這個標的停用的策略（不產生新訊號）。UT Bot 快慢線只在指定的主幣開，其他主幣、雷達、自選幣都不做；五柱共振已停用（沒有指定的幣）。"""
    off = {"radar": RADAR_OFF_STRATEGIES, "core": CORE_OFF_STRATEGIES}.get(kind, set())
    return off | {k for k, coins in COIN_STRATEGIES.items() if kind != "core" or key not in coins}


def core_trades(strategy: str | None, key: str, configured) -> bool:
    """主幣這個策略下不下實單。UT Bot 快慢線寫死在指定的幣、五柱共振已停用，都不看 .env（TRADE_CORE_STRATEGIES 只管其他策略）。"""
    return key in COIN_STRATEGIES[strategy] if strategy in COIN_STRATEGIES else strategy in configured


def hidden_record(sig: dict) -> bool:
    """使用者 2026-12-26：停用策略的舊紀錄不顯示、不算進績效（資料庫照留）。
    停用前就開、還沒出場的即時單照常顯示與追蹤，出場後才隱藏。"""
    from app.markets import CORE, MARKET_BY_KEY, RETIRED_BY_KEY
    strat = sig["strategy"]
    if strat not in RADAR_HIDDEN_STRATEGIES | CORE_OFF_STRATEGIES:
        return False
    if sig["status"] == "OPEN" and sig["mode"] == "live":
        return False
    key, radar_paper = sig["market"], bool((sig.get("params") or {}).get("radar_paper"))
    # 已移出主幣的（ZEC）：主幣時期的紀錄照主幣算；之後若以雷達小幣身分開單則照雷達算
    if key in {m.key for m in CORE} or (key in RETIRED_BY_KEY and not radar_paper):
        return strat in CORE_OFF_STRATEGIES or (radar_paper and strat in RADAR_HIDDEN_STRATEGIES)
    m = MARKET_BY_KEY.get(key)
    if m is not None and m.kind == "watch" and not radar_paper:
        return False
    return strat in RADAR_HIDDEN_STRATEGIES
# 使用者 2026-12-09：評分門檻（R010 加密版）。這些策略要等 1H 收盤確認、分數 ≥ 門檻才通知與開模擬單
WB_GATES = {"supertrend": 90}  # 90 分本身就要 1H 確認。F 於 v0.4.39 依使用者決定改回現行（回測顯示門檻沒有更好）
