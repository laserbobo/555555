"""4H 雙孕線突破（R020，參考 Trader-Archives 收錄的「華爾街沒有名字 @WallStreet0Name」公開推文；
只取概念自行量化，原文沒有程式碼，作者也明說不公開他的指標）。

原文要點（2025-05-11、2026-02-11 推文）：
- 「4h 雙孕線形態，做上破和下破，甚至回踩和回抽」「下破摸空，損位清晰，小止損」。
- 「雙孕線有 2 根 K 線，相當於在這裡橫盤；孕線的實體下沿＝橫盤的支撐，跌破就是下破雙孕線」。
- 常見位置：一段急漲／急跌之後的橫盤；目標常看 4H 長週期均線（MA120、EMA144/169）。

本專案的量化定義（原文未量化的部分都是我們自己定的）：
- 母線 M：實體 ≥ 0.5 ATR14。之後連續兩根 K 線的「實體」都落在 M 的實體範圍內（mode="body"，預設）；
  mode="hl" 改用傳統定義（最高／最低都在 M 的高低點內）。
- 區間＝M 的實體上下沿（hl 模式用 M 的高低點）。第二根孕線收盤才確認形態，之後 6 根 4H 內
  第一次收盤越過區間 ± 0.1 ATR 的方向就是訊號；先破哪邊做哪邊，觸發或過期後此形態作廢。
- 進場＝突破 K 線收盤；止損＝區間另一側外 0.1 ATR（stop="zone"），或區間中線（stop="mid"，小止損）。
- 出場（exit="trail"，預設）：1R 出一半並保本，其餘在超級趨勢翻向時出場（與 F／SNR 相同）；
  exit="2r"：2R 全部出場。
- 過濾（filt）：None 不過濾；"daily"＝只做日線 MA120 方向（用前一根已收盤日線）；
  "reversal"＝只做「前 20 根淨走勢 ≥ 3 ATR 之後的反向突破」（原文的抓反轉用法）；
  "trend"＝只做順著前 20 根走勢方向的突破。
只回測，不通知、不開模擬單、不顯示在網頁。
"""
from __future__ import annotations

from app.indicators import Candle, atr
from app.signal import Signal

DAY = 86400
INSIDE2_PARAMS = {"atr": 14, "mother_body_atr": 0.5, "mode": "body", "window": 6, "buf": 0.1,
                  "stop": "zone", "exit": "trail", "filt": None, "run_len": 20, "run_atr": 3.0,
                  "daily_ma": 120, "max_hold_bars": 180}


def _daily_ma(candles: list[Candle], n: int) -> list[float | None]:
    """每根 4H 對應「前一根已收盤日線」的日線收盤 SMA(n)。"""
    closes: list[float] = []     # 已收盤日線的收盤價
    out: list[float | None] = [None] * len(candles)
    cur_day, last_close = None, None
    for i, c in enumerate(candles):
        d = c.ts - c.ts % DAY
        if cur_day is not None and d != cur_day and last_close is not None:
            closes.append(last_close)
        cur_day, last_close = d, c.close
        if len(closes) >= n:
            out[i] = sum(closes[-n:]) / n
    return out


def detect_inside2(candles: list[Candle], params: dict | None = None) -> list[Signal]:
    p = {**INSIDE2_PARAMS, **(params or {})}
    n = len(candles)
    a = atr(candles, p["atr"])
    dma = _daily_ma(candles, p["daily_ma"]) if p["filt"] == "daily" else None
    out: list[Signal] = []
    i = 2
    while i < n:
        m, b1, b2 = candles[i - 2], candles[i - 1], candles[i]
        av = a[i - 2]
        if not av:
            i += 1
            continue
        if p["mode"] == "hl":
            top, bot = m.high, m.low
            ok = all(b.high <= top and b.low >= bot for b in (b1, b2))
        else:
            top, bot = max(m.open, m.close), min(m.open, m.close)
            ok = all(max(b.open, b.close) <= top and min(b.open, b.close) >= bot for b in (b1, b2))
        if not ok or abs(m.close - m.open) < p["mother_body_atr"] * av:
            i += 1
            continue
        # 形態於第 i 根收盤確認；往後 window 根內找第一次收盤突破
        fired = None
        for j in range(i + 1, min(n, i + 1 + p["window"])):
            aj = a[j - 1] or av
            c = candles[j]
            if c.close > top + p["buf"] * aj:
                fired = (j, "LONG", aj)
                break
            if c.close < bot - p["buf"] * aj:
                fired = (j, "SHORT", aj)
                break
        if fired is None:
            i += 1
            continue
        j, direction, aj = fired
        sg = 1 if direction == "LONG" else -1
        c = candles[j]
        keep = True
        if p["filt"] == "daily":
            keep = dma[j] is not None and (c.close - dma[j]) * sg > 0  # type: ignore[index,operator]
        elif p["filt"] in ("reversal", "trend"):
            k0 = i - 2 - p["run_len"]
            if k0 < 0:
                keep = False
            else:
                run = m.close - candles[k0].close   # 母線（含）之前 run_len 根的淨走勢
                strong = abs(run) >= p["run_atr"] * av
                same = run * sg > 0
                keep = strong and (same if p["filt"] == "trend" else not same)
        if keep:
            entry = c.close
            if p["stop"] == "mid":
                stop = (top + bot) / 2
            else:
                stop = bot - p["buf"] * aj if sg > 0 else top + p["buf"] * aj
            risk = (entry - stop) * sg
            if risk > 0:
                if p["exit"] == "2r":
                    tp1, plan = entry + sg * 2 * risk, "full_at_tp1"
                else:
                    tp1, plan = entry + sg * risk, "half_tp1_trail"
                word = "上破" if sg > 0 else "下破"
                out.append(Signal(
                    strategy="inside2", strategy_version="inside2-v1", direction=direction,
                    bar_index=j, bar_ts=c.ts, entry=entry, stop=stop, tp1=tp1, tp2=None, tp3=None,
                    exit_plan=plan, max_hold_bars=p["max_hold_bars"],
                    reasons=[f"形態：4H 雙孕線（母線實體 {bot:.6g}–{top:.6g}，後兩根實體都在其內）",
                             f"觸發：收盤{word}區間 ± {p['buf']} ATR",
                             f"止損：{stop:.6g}",
                             "出場：1R 出一半並保本，其餘超級趨勢翻向出場" if plan == "half_tp1_trail" else "出場：2R 全部出場"],
                    params=dict(p)))
        i = j + 1   # 此形態已觸發，從突破後重新找
    return out
