"""SNR 撐壓突破策略（參考 TradingView「Adaptive SNR & S/R Pro [W.AIgo]」，MPL-2.0；
只依其公開說明的概念自行重寫，未複製原始碼）。

撐壓區：
- 主級（左右 10 根）與次級（左右 5 根）轉折高低點，於右側 K 線收盤確認當根才登錄（不看未來）。
- 區間半寬 = 0.35 × ATR14[前一根] ×（主級 1.15／次級 0.90）。
- 新轉折落在同極性區間中心 0.80 ATR 內 → 以觸碰次數加權合併中心價，不重複畫區。
- 確認當根收盤已越過區間＋緩衝 → 直接登錄為互換極性（破壓轉撐／破撐轉壓）。
- 收盤越過區間邊緣＋0.12 ATR 緩衝＝打穿：原生區翻轉極性一次；互換區再被打穿就退役。
- 最多追蹤 40 區，滿了先淘汰「證據分 − 距現價 ATR 倍數 × 0.65」最低的。

突破訊號（突破+／跌破-）：打穿撐壓區的那根 K 線同時通過
1. 收盤越過區間邊緣＋0.12 ATR；2. 順向 K 線且實體至少 45% 在區間外；3. 真實波幅 ≥ 0.85 ATR；
4. 成交量 ≥ 20 根均量 × 0.90；5. 實體路徑效率 SNR(14) ≥ 0.55，或 SNR ≥ 0.55×0.75 且 TNR 加速（> 3 根均值）。

交易（只回測，不通知、不開模擬單）：進場＝訊號 K 線收盤；止損＝被打穿區間的另一側外 0.12 ATR
（價格收回區間另一側＝突破失敗）；1R 出一半並保本，其餘在超級趨勢翻向時出場（與 F 的趨勢延續出場相同）。
"""
from __future__ import annotations

from app.indicators import Candle, atr, true_range
from app.signal import Signal

SNR_PARAMS = {"major": 10, "minor": 5, "atr": 14, "half_width": 0.35, "major_mult": 1.15, "minor_mult": 0.90,
              "merge_tol": 0.80, "break_buf": 0.12, "pool": 40, "body_min": 0.45, "tr_min": 0.85,
              "vol_len": 20, "vol_min": 0.90, "eff_len": 14, "tnr_smooth": 3, "snr_min": 0.55,
              "stop_mode": "zone", "entry_mode": "break", "retest_bars": 12, "max_hold_bars": 180}


def path_efficiency(candles: list[Candle], n: int) -> tuple[list[float | None], list[float | None]]:
    """SNR＝|收盤 − n−1 根前開盤| ÷ n 根實體絕對值總和；TNR＝|收盤 − n 根前收盤| ÷ n 根收盤變動絕對值總和（0..1）。"""
    m = len(candles)
    snr: list[float | None] = [None] * m
    tnr: list[float | None] = [None] * m
    for i in range(n, m):
        body = sum(abs(c.close - c.open) for c in candles[i - n + 1: i + 1])
        if body > 0:
            snr[i] = min(1.0, abs(candles[i].close - candles[i - n + 1].open) / body)
        path = sum(abs(candles[k].close - candles[k - 1].close) for k in range(i - n + 1, i + 1))
        if path > 0:
            tnr[i] = min(1.0, abs(candles[i].close - candles[i - n].close) / path)
    return snr, tnr


class _Zone:
    __slots__ = ("center", "hw", "res", "flipped", "touches", "major", "born")

    def __init__(self, center, hw, res, flipped, major, born):
        self.center, self.hw, self.res, self.flipped = center, hw, res, flipped
        self.touches, self.major, self.born = 1, major, born

    @property
    def top(self):
        return self.center + self.hw

    @property
    def bot(self):
        return self.center - self.hw

    def score(self) -> int:
        return (2 if self.major else 1) * 3 + min(6, self.touches) * 2 + (2 if self.flipped else 0)


def _pivots(candles: list[Candle], left: int, right: int) -> tuple[dict[int, float], dict[int, float]]:
    """{確認 K 線索引: 價位}。高點須嚴格高於左側、不低於右側（低點對稱）。"""
    hi, lo = {}, {}
    for p in range(left, len(candles) - right):
        h, low = candles[p].high, candles[p].low
        if all(candles[k].high < h for k in range(p - left, p)) and all(candles[k].high <= h for k in range(p + 1, p + right + 1)):
            hi[p + right] = h
        if all(candles[k].low > low for k in range(p - left, p)) and all(candles[k].low >= low for k in range(p + 1, p + right + 1)):
            lo[p + right] = low
    return hi, lo


def detect_snr_break(candles: list[Candle], params: dict | None = None) -> list[Signal]:
    p = {**SNR_PARAMS, **(params or {})}
    n = len(candles)
    a = atr(candles, p["atr"])
    tr = true_range(candles)
    snr, tnr = path_efficiency(candles, p["eff_len"])
    piv = []
    for major, lr in ((True, p["major"]), (False, p["minor"])):
        hi, lo = _pivots(candles, lr, lr)
        piv.append((major, hi, lo))
    zones: list[_Zone] = []
    out: list[Signal] = []
    pending: list[tuple[Signal, _Zone]] = []   # 劇本 A：突破後等回踩
    for i in range(1, n):
        a1 = a[i - 1]
        if not a1:
            continue
        c = candles[i]
        buf = p["break_buf"] * a1
        # 1) 既有區間：收盤打穿 → 翻轉或退役，並記下本根打穿的方向
        up_broken: list[_Zone] = []
        dn_broken: list[_Zone] = []
        keep: list[_Zone] = []
        for z in zones:
            if z.res and c.close > z.top + buf:
                up_broken.append(z)
                if z.flipped:
                    continue          # 撐轉壓再被向上打穿 → 退役
                z.res, z.flipped = False, True
            elif not z.res and c.close < z.bot - buf:
                dn_broken.append(z)
                if z.flipped:
                    continue
                z.res, z.flipped = True, True
            keep.append(z)
        zones = keep
        # 2a) 劇本 A：先前突破的區間（已翻成虛線）被回踩不破、收順向 K 線 → 進場
        if pending:
            live = []
            for s0, z in pending:
                if z not in zones or i - s0.bar_index > p["retest_bars"]:
                    continue          # 已退役（回踩失敗）或等太久
                r = _retest(candles, i, a1, s0, z, p)
                if r:
                    out.append(r)
                    pending = []
                    break
                live.append((s0, z))
            else:
                pending = live
        # 2) 突破訊號（打穿當根檢查五道濾網）
        hit = _breakout(candles, i, a1, tr, snr, tnr, p, up_broken, dn_broken)
        if hit:
            if p["entry_mode"] == "retest":
                pending = [x for x in pending if x[0].direction != hit[0].direction] + [hit]
            else:
                out.append(hit[0])
        # 3) 本根確認的新轉折 → 登錄／合併
        for major, hi, lo in piv:
            for res, table in ((True, hi), (False, lo)):
                price = table.get(i)
                if price is None:
                    continue
                base = p["half_width"] * a1 * (p["major_mult"] if major else p["minor_mult"])
                # 預突破修正：確認當根收盤已越過 → 互換極性
                is_res, flipped = res, False
                if res and c.close > price + base + buf:
                    is_res, flipped = False, True
                elif not res and c.close < price - base - buf:
                    is_res, flipped = True, True
                near = [z for z in zones if z.res == is_res and abs(z.center - price) <= p["merge_tol"] * a1]
                if near:
                    z = min(near, key=lambda z: abs(z.center - price))
                    z.center = (z.center * z.touches + price) / (z.touches + 1)
                    z.touches += 1
                    z.hw = min(base * 1.55, max(z.hw, base))
                    z.major = z.major or major
                    continue
                if len(zones) >= p["pool"]:
                    worst = min(zones, key=lambda z: z.score() - abs(z.center - c.close) / a1 * 0.65)
                    zones.remove(worst)
                zones.append(_Zone(price, base, is_res, flipped, major, i))
    return out


def _retest(candles, i, a1, s0: Signal, z: _Zone, p) -> Signal | None:
    """回踩確認：本根碰到翻轉後的區間（多：最低價 ≤ 區間上緣），收盤仍在區間外、收順向 K 線。"""
    c = candles[i]
    sg = 1 if s0.direction == "LONG" else -1
    touched = c.low <= z.top if sg > 0 else c.high >= z.bot
    held = c.close > z.top if sg > 0 else c.close < z.bot
    if not (touched and held and (c.close - c.open) * sg > 0):
        return None
    buf = p["break_buf"] * a1
    stop = (z.bot - buf) if sg > 0 else (z.top + buf)
    risk = (c.close - stop) * sg
    if risk <= 0:
        return None
    return Signal(
        strategy="snr_break", strategy_version="snr-retest-v1", direction=s0.direction, bar_index=i, bar_ts=c.ts,
        entry=c.close, stop=stop, tp1=c.close + sg * risk, tp2=None, tp3=None, exit_plan="half_tp1_trail",
        max_hold_bars=p["max_hold_bars"],
        reasons=[f"劇本 A：{i - s0.bar_index} 根前高順暢{'突破' if sg > 0 else '跌破'}，本根回踩{'破壓轉撐' if sg > 0 else '破撐轉壓'}區 {z.bot:.6g}–{z.top:.6g} 不破並收{'陽' if sg > 0 else '陰'}線",
                 f"止損：{stop:.6g}（區間另一側外 {p['break_buf']} ATR）",
                 "出場：1R 出一半並保本，其餘在超級趨勢翻向時出場"],
        params={k: v for k, v in p.items()})


def _breakout(candles, i, a1, tr, snr, tnr, p, up_broken, dn_broken):
    c = candles[i]
    for direction, broken in (("LONG", up_broken), ("SHORT", dn_broken)):
        if not broken:
            continue
        sg = 1 if direction == "LONG" else -1
        body = (c.close - c.open) * sg
        if body <= 0:
            continue
        # 被打穿區間中最靠近收盤的那一個（決定「區間外」的邊緣與止損）
        z = max(broken, key=lambda z: z.top) if sg > 0 else min(broken, key=lambda z: z.bot)
        edge = z.top if sg > 0 else z.bot
        outside = (c.close - max(c.open, edge)) if sg > 0 else (min(c.open, edge) - c.close)
        if outside / body < p["body_min"]:
            continue
        if tr[i] < p["tr_min"] * a1:
            continue
        if p["vol_min"] > 0 and i >= p["vol_len"]:
            va = sum(x.volume for x in candles[i - p["vol_len"] + 1: i + 1]) / p["vol_len"]
            if va > 0 and c.volume < p["vol_min"] * va:
                continue
        s, t = snr[i], tnr[i]
        if s is None:
            continue
        k = p["tnr_smooth"]
        tw = tnr[i - k + 1: i + 1]
        accel = t is not None and all(x is not None for x in tw) and t > sum(tw) / k
        if not (s >= p["snr_min"] or (s >= p["snr_min"] * 0.75 and accel)):
            continue
        entry = c.close
        buf = p["break_buf"] * a1
        if p["stop_mode"] == "bar":
            stop = c.low - 0.5 * a1 if sg > 0 else c.high + 0.5 * a1
        elif p["stop_mode"] == "atr":
            stop = entry - sg * 1.5 * a1
        else:
            stop = (z.bot - buf) if sg > 0 else (z.top + buf)
        risk = (entry - stop) * sg
        if risk <= 0:
            continue
        return (Signal(
            strategy="snr_break", strategy_version="snr-break-v1", direction=direction, bar_index=i, bar_ts=c.ts,
            entry=entry, stop=stop, tp1=entry + sg * risk, tp2=None, tp3=None, exit_plan="half_tp1_trail",
            max_hold_bars=p["max_hold_bars"],
            reasons=[f"突破：收盤{'站上阻力' if sg > 0 else '跌破支撐'}區 {z.bot:.6g}–{z.top:.6g}（{'主' if z.major else '次'}級，觸碰 {z.touches} 次）",
                     f"濾網：實體 {outside / body:.0%} 在區間外、TR {tr[i] / a1:.2f} ATR、SNR {s:.2f}" + (f"、TNR {t:.2f}" if t is not None else ""),
                     f"止損：{stop:.6g}（區間另一側外 {p['break_buf']} ATR）",
                     "出場：1R 出一半並保本，其餘在超級趨勢翻向時出場"],
            params={k: v for k, v in p.items()}), z)
    return None
