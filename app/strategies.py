"""訊號規則。每條規則只用 R004 中定義清楚、可量化的部分，並依角色分工：
方向（趨勢）／位置／進場觸發／止損（ATR 分檔）／出場。

所有判斷只用「到第 i 根為止」的已收盤 K 線，不看未來資料。
進場參考價＝訊號 K 線收盤價（24 小時市場中約等於下一根開盤價）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.indicators import Candle, atr, ema, macd_hist


@dataclass
class Signal:
    strategy: str
    strategy_version: str
    direction: str            # LONG / SHORT
    bar_index: int
    bar_ts: int               # 訊號 K 線開盤時間（UTC 秒）
    entry: float
    stop: float
    tp1: float
    tp2: float | None
    tp3: float | None
    exit_plan: str            # full_at_tp1 / half_tp1_be_tp3
    max_hold_bars: int
    reasons: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop)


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
    出場：1R 出一半、止損移到進場價，其餘在 3R 或保本或 60 根 K 線到期時出場。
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
                     "出場：1R 出一半並將止損移到進場價，其餘在 3R、保本或 60 根 K 線到期時出場"],
            params={**p, "tunnel": list(p["tunnel"]), "trend": list(p["trend"]),
                    "tp_r": list(p["tp_r"])}))
    return out


# ------------------------------------------------------------------ S1 MACD
MACD_PARAMS = {"fast": 12, "slow": 26, "signal": 9, "atr": 14, "lookback": 80,
               "swing": 3, "shrink_ratio": 0.8, "min_troughs": 2, "tp_r": 1.1,
               "max_hold_bars": 30}


def _extreme_points(h: list[float | None], i_max: int, sign: int, swing: int) -> list[int]:
    """柱狀圖在零軸下（sign=-1）的波谷或零軸上（sign=+1）的波峰；需為前後 swing 根內的極值。"""
    pts = []
    for x in range(swing, i_max + 1):
        v = h[x]
        if v is None or v * sign <= 0:
            continue
        window = [h[y] for y in range(x - swing, min(len(h), x + swing + 1)) if y <= i_max]
        if any(w is None for w in window):
            continue
        if sign < 0 and v == min(window):  # type: ignore[type-var]
            pts.append(x)
        if sign > 0 and v == max(window):  # type: ignore[type-var]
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
            pts = [x for x in _extreme_points(h, t0 - 1, sign, p["swing"])
                   if x >= t0 - p["lookback"] and x < t0 - p["swing"]]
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


STRATEGIES = {"vegas": detect_vegas, "macd_div": detect_macd_divergence}
STRATEGY_NAMES = {"vegas": "Vegas 隧道回踩", "macd_div": "MACD 柱背離"}
