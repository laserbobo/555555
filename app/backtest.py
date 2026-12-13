"""策略驗證：用交易所真實歷史 K 線回測所有候選策略。

- 規則與即時引擎相同；成本（手續費、滑價、資金費率）照算；同 K 線先後不明一律算止損。
- 同一市場同一策略一次只持有一筆。
- 依時間切成樣本內（前 70%）與樣本外（後 30%）。參數一律沿用原文或固定值，沒有針對資料調參，
  樣本外是用來檢查「是否只是剛好在某段行情有效」。
- 判定：樣本外至少 15 筆且樣本內、樣本外的平均 R（扣成本）都 > 0 → 通過；樣本外不足 15 筆 → 樣本不足；其餘 → 未通過。

用法（在主機上）：sudo docker compose exec app python -m app.backtest
"""
from __future__ import annotations

import argparse
import bisect
import asyncio
import json
import os
import time
from datetime import datetime

import httpx

from app.config import Settings, load_settings
from app.grading import grade
from app.indicators import Candle, atr
from app.markets import MARKETS, set_watchlist
from app.score import score_signal
from app.state import grade_signal
from app.metrics import TAIPEI, as_ret, summarise
from app.sources.base import TF_SECONDS, SourceError
from app.store import Store
from app.studies import volflat_study
from app.strategies import EXPERIMENTAL, MACD_PARAMS, ALL_DETECTORS, BACKTEST_PLAN, EXIT_FLAGS, REVERSAL_FLAGS, REVERSAL_NAMES, STRATEGY_NAMES

# 約 2020 年起（2026 年底往回約 7 年）；上市較晚的幣自然較短
HISTORY = {"1h": 61000, "4h": 15300, "1d": 2600}
WARMUP = {"1h": 900, "4h": 700, "1d": 100}
IS_FRACTION = 0.7
MIN_OOS = 15          # 單一市場
# 報告對應的程式版本：策略、評分或驗證規則改了就升，主機會自動重跑驗證
# 規則（策略、評分、驗證、模型版本）改了就手動升版；策略名單「新增」由 report_ok() 自動判斷（缺策略＝要重跑），
# 「移除」策略不影響其他策略的結果，所以舊執行照樣有效。
CODE_VERSION = "bt-2026-12-10a-tp1-70"   # 2026-12-10：有 TP2 的單 TP1 出 70%（原 50%）


USER_MIN_N = 30


def user_verdict(n: int, total_r: float | None) -> str:
    """使用者 2026-12-09 定的結論規則（「通不通過我說的算」）：全期扣成本合計賺錢就算通過；筆數 < 30 → 樣本不足。
    嚴格的滾動檢驗仍會算，放在明細當參考（strict_verdict）。"""
    if n < USER_MIN_N:
        return "樣本不足"
    return "通過" if (total_r or 0) > 0 else "未通過"


def _sum_verdict(x: dict) -> str:
    n = (x.get("in_sample") or {}).get("closed", 0) + (x.get("out_of_sample") or {}).get("closed", 0)
    t = ((x.get("in_sample") or {}).get("total_r") or 0) + ((x.get("out_of_sample") or {}).get("total_r") or 0)
    return user_verdict(n, t)


def report_ok(rep: dict | None) -> bool:
    """這份回測報告能不能當作「目前」的驗證：同規則版本，且包含目前名單上的每一個策略。"""
    if not rep or rep.get("code_version") != CODE_VERSION:
        return False
    have = {(x["strategy"], x["tf"]) for x in rep.get("summary", [])}
    return all(k in have for k in BACKTEST_PLAN)
MIN_OOS_POOLED = 30   # 策略合計（上線判定用）
# 滾動檢驗（使用者 2026-12-09 選定）：整段期間按時間切 WF_SEGMENTS 段
WF_SEGMENTS = 5
WF_MIN_SEG = 10       # 一段至少這麼多筆才算「有結果」
WF_MIN_TOTAL = 100    # 策略合計至少筆數（單一市場 50）
WF_MIN_TOTAL_MARKET = 50


# 止損方案對照（只回測，不影響即時）：現行／止損上限 10%（超過就不做）／緊止損／緊止損＋上限
STOP_CAP_PCT = 10.0
STOP_COMPARE = False   # 使用者 2026-12-09 已依對照選定方案（Vegas、超級趨勢緊止損；全部上限 10%）；不再每次多跑三倍
STOP_VARIANTS = ("現行", "上限10%", "緊止損", "緊止損＋上限10%")
TIGHT_BUFFER = {"vegas_vol": 0.5, "adx_stochrsi": 0.5, "macd_div": 0.5}   # 訊號 K 線高低點外 0.5 ATR（原 1–2 ATR）
TIGHT_CAP_ATR = {"supertrend": 1.5, "model_d": 2.0, "model_f": 2.0}       # 止損最多這麼多 ATR
R_BASED = {"vegas_vol", "adx_stochrsi", "macd_div", "supertrend"}         # TP 是止損的倍數 → 跟著縮


def tighten(s, strategy: str, candles: list[Candle], a: float):
    """回傳止損收緊後的訊號複本（只會更近，不會更遠）；R 倍數型策略的 TP 依原倍數重算。"""
    import copy
    if not a or a <= 0:
        return s
    c = candles[s.bar_index]
    sgn = 1 if s.direction == "LONG" else -1
    if strategy in TIGHT_BUFFER:
        new = (c.low - TIGHT_BUFFER[strategy] * a) if sgn > 0 else (c.high + TIGHT_BUFFER[strategy] * a)
    elif strategy in TIGHT_CAP_ATR:
        new = s.entry - sgn * TIGHT_CAP_ATR[strategy] * a
    else:
        return s
    if sgn * (s.entry - new) <= 0 or sgn * (s.entry - new) >= sgn * (s.entry - s.stop):
        return s
    t = copy.copy(s)
    old_risk, risk = abs(s.entry - s.stop), abs(s.entry - new)
    t.stop = new
    if strategy in R_BASED:
        for k in ("tp1", "tp2", "tp3"):
            v = getattr(s, k)
            if v is not None:
                setattr(t, k, s.entry + sgn * abs(v - s.entry) / old_risk * risk)
    return t


def confirm_1h_trade(s, h1: list, k: int, candles: list, idx_of: dict, flags, settings: Settings) -> dict | None:
    """1H 確認版（只回測）：訊號收盤後的第一根 1H 收盤要順向才進場，進場價改成那根 1H 收盤；止損與目標價不變。
    回傳 {"net_r", "risk_pct", ...}；沒確認或價格已越過 TP1 → {"skip": True}。"""
    if k >= len(h1):
        return None
    sg = 1 if s.direction == "LONG" else -1
    first = h1[k]
    if (first.close - s.entry) * sg <= 0:
        return {"skip": True}
    entry = first.close
    if (s.stop - entry) * sg >= 0 or (s.tp1 - entry) * sg <= 0:
        return {"skip": True}
    side = None
    if flags is not None:
        side = flags[0] if s.direction == "LONG" else flags[1]
    bars = h1[k + 1: k + 1 + s.max_hold_bars * 4]
    ef = None
    if side is not None:
        ef = []
        for c in bars:
            i4 = idx_of.get(c.ts - c.ts % 14400)
            ef.append(bool(i4 is not None and (c.ts + 3600) % 14400 == 0 and side[i4]))
    o = grade(s.direction, entry, s.stop, s.tp1, s.tp2, s.tp3, s.exit_plan, s.max_hold_bars * 4,
              bars, 3600, settings.costs, exit_flags=ef)
    if o.status != "CLOSED":
        return None
    return {"net_r": o.net_r, "risk_pct": round(abs(entry - s.stop) / entry * 100, 4), "tp1_hit": o.tp1_hit}


TP1_FRACS = (0.0, 0.5, 0.7, 1.0)   # TP1 出場比例對照（只回測，不影響即時）


def tp1_variants(s, o, candles, tf_sec, settings, ef, sub_bars, rev, strategy) -> dict | None:
    """同一筆交易、同一段 K 線，只改 TP1 出場比例：{"0": 淨R, "50": …, "70": …, "100": …}。
    - 碰到 TP1 之後，剩下的部位止損移到進場價；有 TP2 的單等 TP2，沒有 TP2 的單等「反轉」
      （Vegas＋量能、超級趨勢用原本的出場規則；MACD、F 用 REVERSAL_FLAGS，且只在碰到 TP1 之後才生效）。
    - 0%：碰到 TP1 什麼都不賣，只把止損移到進場價。100%：TP1 全部出場。
    - 沒碰到 TP1 的交易每一種比例都一樣（照原規則止損／規則出場／到期）。
    任一比例在資料尾端還沒結束 → None（整筆不列入對照，保持同一批交易）。"""
    if rev is None:
        return None
    if not o.tp1_hit:
        return {str(round(f * 100)): o.net_r for f in TP1_FRACS}
    own = strategy in EXIT_FLAGS
    out = {}
    for f in TP1_FRACS:
        if s.exit_plan == "half_tp1_be_tp3":
            plan, flags_v, after = s.exit_plan, ef, False
        else:
            plan = "half_tp1_trail"
            flags_v = ef if own else (rev[0] if s.direction == "LONG" else rev[1])[s.bar_index + 1:]
            after = not own
        v = grade(s.direction, s.entry, s.stop, s.tp1, s.tp2, s.tp3, plan, s.max_hold_bars,
                  candles[s.bar_index + 1:], tf_sec, settings.costs, exit_flags=flags_v, sub_bars=sub_bars,
                  tp1_frac=f, flags_after_tp1=after)
        if v.status != "CLOSED":
            return None
        out[str(round(f * 100))] = v.net_r
    return out


HOLD_COMPARE = {"macd_div": (30, 60, 90)}   # 最長持有根數對照（只回測，不影響即時；使用者 2026-12-10）


def hold_trades(strategy: str, candles: list[Candle], tf: str, settings: Settings, sub_bars, sigs,
                hold: int, one_at_a_time: bool) -> tuple[list[dict], int]:
    """同一批訊號、只改最長持有根數重算（其餘規則與即時相同：止損 > 10% 不做、TP1 全出、到期以最後一根收盤平倉）。
    one_at_a_time=True：同標的同策略一次只持有一筆（與主回測、即時相同），持有越久越多訊號被前一筆擋掉；
    False：每個訊號都各自算（不管重疊），是「完全同一批訊號」的比較。回傳 (交易, 被前一筆擋掉的訊號數)。"""
    import copy
    tf_sec = TF_SECONDS[tf]
    out: list[dict] = []
    busy_until, blocked = 0, 0
    for s in sigs:
        if s.bar_index < WARMUP[tf] - 1:
            continue
        if s.entry and abs(s.entry - s.stop) / s.entry * 100 > STOP_CAP_PCT:
            continue
        bar_close = s.bar_ts + tf_sec
        if one_at_a_time and bar_close < busy_until:
            blocked += 1
            continue
        t = copy.copy(s)
        t.max_hold_bars = hold
        o = grade(t.direction, t.entry, t.stop, t.tp1, t.tp2, t.tp3, t.exit_plan, hold,
                  candles[t.bar_index + 1:], tf_sec, settings.costs, sub_bars=sub_bars)
        if o.status != "CLOSED":
            if one_at_a_time:
                break
            continue
        busy_until = o.exit_ts or bar_close
        out.append({"bar_close_ts": bar_close, "net_r": o.net_r, "exit_reason": o.exit_reason,
                    "risk_pct": round(abs(t.entry - t.stop) / t.entry * 100, 4) if t.entry else None,
                    "hold_h": round(((o.exit_ts or bar_close) - bar_close) / 3600, 1)})
    return out, blocked


COOLDOWN_HOURS = (12, 24, 48)   # 止損後冷卻期對照（只回測，不影響即時；朋友 WEI 建議、使用者 2026-12-11）
COOLDOWN_SCOPES = {"same": "同策略同標的", "any": "同標的任何策略"}


def cooldown_runs(market_key: str, per: dict, candles: list[Candle], tf: str, settings: Settings, sub_bars) -> dict:
    """同一市場、四個策略的訊號，照時間順序重跑「止損後冷卻 N 小時不再進場」。
    per = {策略: (訊號, 出場旗標)}。其餘規則與主回測相同（止損 > 10% 不做、同標的同策略一次一筆、已扣成本）。
    「止損」＝整筆以原始止損價出場（exit_reason STOP）；TP1 後移保本被掃（BE）不算。
    冷卻：前一筆止損出場時間 ≤ 新訊號 K 線收盤、且相隔 < N 小時 → 新訊號不做（記為被冷卻擋掉）。
    回傳 {("cool", 策略, 範圍, 小時): [交易…, {"blocked": n}]}；小時 0 ＝現行（不冷卻）。
    每個訊號的結果只算一次（快取），各方案只差在哪些訊號被做。"""
    tf_sec = TF_SECONDS[tf]
    cands = []
    for strategy, (sigs, flags) in per.items():
        for s in sigs:
            if s.bar_index < WARMUP[tf] - 1:
                continue
            if s.entry and abs(s.entry - s.stop) / s.entry * 100 > STOP_CAP_PCT:
                continue
            cands.append((s.bar_ts + tf_sec, strategy, s, flags))
    cands.sort(key=lambda c: (c[0], c[1]))
    cache: dict = {}

    def outcome(strategy, s, flags):
        k = (strategy, s.bar_index, s.direction)
        if k not in cache:
            ef = None
            if flags is not None:
                ef = (flags[0] if s.direction == "LONG" else flags[1])[s.bar_index + 1:]
            o = grade(s.direction, s.entry, s.stop, s.tp1, s.tp2, s.tp3, s.exit_plan, s.max_hold_bars,
                      candles[s.bar_index + 1:], tf_sec, settings.costs, exit_flags=ef, sub_bars=sub_bars)
            cache[k] = o if o.status == "CLOSED" else None
        return cache[k]

    out: dict = {}
    plans = [("same", 0)] + [(sc, h) for sc in COOLDOWN_SCOPES for h in COOLDOWN_HOURS]
    for scope, hours in plans:
        busy: dict = {}
        ended: set = set()
        stops: list = []   # (出場時間, 策略)
        res = {st: [] for st in per}
        blocked = {st: 0 for st in per}
        for bar_close, strategy, s, flags in cands:
            if strategy in ended or bar_close < busy.get(strategy, 0):
                continue
            if hours:
                last = max((x for x, st in stops if x <= bar_close and (scope == "any" or st == strategy)), default=None)
                if last is not None and bar_close - last < hours * 3600:
                    blocked[strategy] += 1
                    continue
            o = outcome(strategy, s, flags)
            if o is None:
                ended.add(strategy)   # 資料尾端尚未結束的部位不計入（與主回測相同）
                continue
            busy[strategy] = o.exit_ts or bar_close
            if o.exit_reason == "STOP":
                stops.append((o.exit_ts or bar_close, strategy))
            res[strategy].append({"bar_close_ts": bar_close, "exit_ts": o.exit_ts or bar_close, "net_r": o.net_r,
                                  "exit_reason": o.exit_reason, "market": market_key,
                                  "risk_pct": round(abs(s.entry - s.stop) / s.entry * 100, 4) if s.entry else None})
        for st in per:
            key_scope = "base" if hours == 0 else scope
            out[("cool", st, key_scope, hours)] = res[st] + [{"blocked": blocked[st], "market": market_key}]
    return out


def _dd(ts: list[dict]) -> float:
    """固定倉位口徑的最大回撤（占倉位報酬率，依出場時間累計；網頁乘倉位）。"""
    cum = peak = dd = 0.0
    for t in sorted(ts, key=lambda t: t["exit_ts"]):
        cum += as_ret(t)["net_r"]
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    return dd


def cooldown_compare(cool: dict) -> list[dict]:
    """止損後冷卻期對照：每個策略＋四策略合計，現行 vs 兩種範圍 × 12／24／48 小時：
    筆數、勝率、平均、合計、最大回撤（占倉位報酬率）、被冷卻擋掉的訊號數、止損筆數。"""
    strategies = [k for k, tf in BACKTEST_PLAN if tf == "4h"]
    plans = [("base", 0)] + [(sc, h) for sc in COOLDOWN_SCOPES for h in COOLDOWN_HOURS]

    def row(items: list[dict], scope: str, hours: int) -> dict:
        ts = [t for t in items if "net_r" in t]
        g = _grp(ts)
        g.update({"label": "現行（不冷卻）" if hours == 0 else f"{COOLDOWN_SCOPES[scope]}・止損後 {hours} 小時",
                  "scope": scope, "hours": hours, "max_dd": _dd(ts),
                  "blocked": sum(t["blocked"] for t in items if "blocked" in t),
                  "stops": sum(1 for t in ts if t["exit_reason"] == "STOP")})
        return g

    out = []
    for st in strategies:
        if not any(cool.get(("cool", st, "base", 0), [])):
            continue
        out.append({"strategy": st, "strategy_name": STRATEGY_NAMES[st], "tf": "4h",
                    "rows": [row(cool.get(("cool", st, sc, h), []), sc, h) for sc, h in plans]})
    if out:
        allrows = []
        for sc, h in plans:
            items = [t for st in strategies for t in cool.get(("cool", st, sc, h), [])]
            allrows.append(row(items, sc, h))
        out.append({"strategy": "all", "strategy_name": "四策略合計", "tf": "4h", "rows": allrows})
    return out


def simulate(strategy: str, candles: list[Candle], tf: str, settings: Settings,
             sub_bars: dict | None = None, market_key: str = "", variant: str = "現行", sigs=None, flags=None,
             with_grade: bool = True, btc_close: dict | None = None, h1: list | None = None) -> list[dict]:
    tf_sec = TF_SECONDS[tf]
    h1_ts = [c.ts for c in h1] if h1 else None
    idx_of = {c.ts: i for i, c in enumerate(candles)} if h1 else None
    if sigs is None:
        sigs = ALL_DETECTORS[strategy](candles)
    if flags is None:
        flags = EXIT_FLAGS[strategy](candles) if strategy in EXIT_FLAGS else None
    atr_v = atr(candles, 14) if "緊" in variant else None
    rev = None
    if variant == "現行" and strategy in REVERSAL_FLAGS:
        rev = flags if strategy in EXIT_FLAGS else REVERSAL_FLAGS[strategy](candles)
    trades: list[dict] = []
    busy_until = 0
    for s in sigs:
        if s.bar_index < WARMUP[tf] - 1:
            continue
        if atr_v is not None:
            s = tighten(s, strategy, candles, atr_v[s.bar_index] or 0.0)
        if variant == "現行" and s.entry and abs(s.entry - s.stop) / s.entry * 100 > STOP_CAP_PCT:
            continue  # 即時規則：止損 > 10% 不開單、不通知 → 回測也不算（2026-12-09 起）
        if "上限" in variant and s.entry and abs(s.entry - s.stop) / s.entry * 100 > STOP_CAP_PCT:
            continue
        bar_close = s.bar_ts + tf_sec
        if bar_close < busy_until:
            continue
        ef = None
        if flags is not None:
            ef = (flags[0] if s.direction == "LONG" else flags[1])[s.bar_index + 1:]
        o = grade(s.direction, s.entry, s.stop, s.tp1, s.tp2, s.tp3, s.exit_plan, s.max_hold_bars,
                  candles[s.bar_index + 1:], tf_sec, settings.costs, exit_flags=ef, sub_bars=sub_bars)
        if o.status != "CLOSED":
            break  # 資料尾端尚未結束的部位不計入
        busy_until = o.exit_ts or bar_close
        tp1_var = tp1_variants(s, o, candles, tf_sec, settings, ef, sub_bars, rev, strategy)
        if not with_grade:
            trades.append({"bar_close_ts": bar_close, "direction": s.direction, "status": "CLOSED",
                           "exit_ts": o.exit_ts, "net_r": o.net_r, "gross_r": o.gross_r, "tp1_hit": o.tp1_hit,
                           "has_tp2": s.exit_plan == "half_tp1_be_tp3", "tp1_var": tp1_var,
                           "best_tp": o.best_tp, "ambiguous": o.ambiguous, "exit_reason": o.exit_reason,
                           "risk_pct": round(abs(s.entry - s.stop) / s.entry * 100, 4) if s.entry else None})
            continue
        g = grade_signal(candles[: s.bar_index + 1], s.direction, strategy, (s.params or {}).get("break_level"), sig=s)
        sc, conf = None, None
        if h1 is not None and tf == "4h":
            k = bisect.bisect_left(h1_ts, bar_close)
            before = h1[max(0, k - 200): k]
            # 4H 收盤當下的分數（不含 1H 確認，避免偷看未來）
            sc = score_signal(candles[: s.bar_index + 1], s.direction, market_key, btc_close, None, before)
            conf = confirm_1h_trade(s, h1, k, candles, idx_of, flags, settings)
            if conf and not conf.get("skip"):
                # 1H 收盤後的完整分數（含確認）→ 對應即時的「1H 確認＋分數門檻」，進場價＝1H 收盤
                sc2 = score_signal(candles[: s.bar_index + 1], s.direction, market_key, btc_close, h1[k: k + 1], before)
                conf["score"] = sc2.get("score") if sc2 else None
        trades.append({"bar_close_ts": bar_close, "direction": s.direction, "status": "CLOSED",
                       "score": sc.get("score") if sc else None, "confirm": conf,
                       "grade": g["grade"], "grade_v1": g["grade_v1"], "grade_v2": g["grade_v2"],
                       "v2_turning": g["v2_turning"], "v2_loc_wide": g["v2_loc_wide"],
                       "exit_ts": o.exit_ts, "net_r": o.net_r, "gross_r": o.gross_r,
                       "has_tp2": s.exit_plan == "half_tp1_be_tp3", "tp1_var": tp1_var,
                       "tp1_hit": o.tp1_hit, "best_tp": o.best_tp, "ambiguous": o.ambiguous,
                       "exit_reason": o.exit_reason,
                       "risk_pct": round(abs(s.entry - s.stop) / s.entry * 100, 4) if s.entry else None,
                       "hold_h": round(((o.exit_ts or bar_close) - bar_close) / 3600, 1)})
    return trades


def _brief(m: dict) -> dict:
    return {k: m[k] for k in ("closed", "tp1_rate", "win_rate", "avg_r", "avg_gross_r", "total_r",
                              "max_drawdown_r", "ambiguous")}


def verdict_of(ins: list[dict], oos: list[dict], min_oos: int) -> str:
    """通過＝扣成本後：①前 70% 平均賺錢 ②後 30% 平均賺錢，且平均減一個標準誤仍 > 0（不是運氣）
    ③全期合計賺錢 ④後 30% 筆數夠。任何一項不符＝未通過；筆數不夠＝樣本不足。"""
    ro = [t["net_r"] for t in oos if t.get("net_r") is not None]
    ri = [t["net_r"] for t in ins if t.get("net_r") is not None]
    if len(ro) < min_oos:
        return "樣本不足"
    mean_o = sum(ro) / len(ro)
    var = sum((x - mean_o) ** 2 for x in ro) / (len(ro) - 1) if len(ro) > 1 else 0.0
    se = (var / len(ro)) ** 0.5
    mean_i = sum(ri) / len(ri) if ri else -1.0
    if mean_i > 0 and mean_o - se > 0 and sum(ri) + sum(ro) > 0:
        return "通過"
    return "未通過"


def verdict_detail(ins: list[dict], oos: list[dict], min_oos: int) -> dict:
    """同 verdict_of 的四項標準，逐項列出數值與是否符合，讓使用者看得到為什麼通過／未通過。"""
    ro = [t["net_r"] for t in oos if t.get("net_r") is not None]
    ri = [t["net_r"] for t in ins if t.get("net_r") is not None]
    mean_i = sum(ri) / len(ri) if ri else None
    mean_o = sum(ro) / len(ro) if ro else None
    se = None
    if len(ro) > 1:
        var = sum((x - mean_o) ** 2 for x in ro) / (len(ro) - 1)
        se = (var / len(ro)) ** 0.5
    total = sum(ri) + sum(ro)
    checks = [
        {"key": "is_mean", "label": "前 70% 平均每筆賺錢", "ok": bool(mean_i is not None and mean_i > 0),
         "value": mean_i, "n": len(ri)},
        {"key": "oos_se", "label": "後 30% 平均扣一個標準誤仍 > 0", "ok": bool(se is not None and mean_o - se > 0),
         "value": mean_o, "se": se, "n": len(ro)},
        {"key": "total", "label": "全期合計賺錢", "ok": total > 0, "value": total},
        {"key": "n_oos", "label": f"後 30% 至少 {min_oos} 筆", "ok": len(ro) >= min_oos, "value": len(ro), "need": min_oos},
    ]
    return {"verdict": verdict_of(ins, oos, min_oos), "checks": checks,
            "failed": [c["key"] for c in checks if not c["ok"]]}


def wf_detail(trades: list[dict], start: int, end: int, min_total: int) -> dict:
    """滾動檢驗：把 start～end 按時間切 WF_SEGMENTS 段（策略參數固定，不在任何一段上調整）。
    通過＝扣成本後全部符合：
      ① 多數段（≥ 3／5）平均每筆賺錢（筆數不足 WF_MIN_SEG 的段不算賺）
      ② 最近一段平均每筆不虧（優勢沒有消失）
      ③ 全期平均扣一個標準誤仍 > 0（不是運氣）
      ④ 全期筆數 ≥ min_total
    筆數不足 → 樣本不足；其他任何一項不符 → 未通過。"""
    k = WF_SEGMENTS
    span = max(1, end - start)
    segs = [[] for _ in range(k)]
    for t in trades:
        if t.get("net_r") is None:
            continue
        idx = min(k - 1, max(0, int((t["bar_close_ts"] - start) * k / span)))
        segs[idx].append(t["net_r"])
    seg_info = [{"from": int(start + span * i / k), "to": int(start + span * (i + 1) / k), "n": len(s),
                 "avg": (sum(s) / len(s)) if s else None, "total": sum(s)} for i, s in enumerate(segs)]
    allr = [x for s in segs for x in s]
    n = len(allr)
    mean = sum(allr) / n if n else None
    se = None
    if n > 1:
        se = (sum((x - mean) ** 2 for x in allr) / (n - 1) / n) ** 0.5
    good = sum(1 for s in seg_info if s["n"] >= WF_MIN_SEG and s["avg"] > 0)
    last = seg_info[-1]
    need = k // 2 + 1
    checks = [
        {"key": "segments", "label": f"至少 {need}／{k} 段平均每筆賺錢", "ok": good >= need, "value": good, "need": need},
        {"key": "recent", "label": "最近一段不虧", "ok": bool(last["n"] > 0 and last["avg"] >= 0), "value": last["avg"], "n": last["n"]},
        {"key": "se", "label": "全期平均扣一個標準誤仍 > 0", "ok": bool(se is not None and mean - se > 0), "value": mean, "se": se, "n": n},
        {"key": "n", "label": f"全期至少 {min_total} 筆", "ok": n >= min_total, "value": n, "need": min_total},
    ]
    if n < min_total:
        verdict = "樣本不足"
    elif all(c["ok"] for c in checks):
        verdict = "通過"
    else:
        verdict = "未通過"
    return {"verdict": verdict, "checks": checks, "failed": [c["key"] for c in checks if not c["ok"]],
            "segments": seg_info}


def evaluate(trades: list[dict], cut_ts: int) -> dict:
    ins = [t for t in trades if t["bar_close_ts"] < cut_ts]
    oos = [t for t in trades if t["bar_close_ts"] >= cut_ts]
    mi, mo, ma = summarise(ins), summarise(oos), summarise(trades)
    verdict = verdict_of(ins, oos, MIN_OOS)
    return {"in_sample": _brief(mi), "out_of_sample": _brief(mo), "all": _brief(ma),
            "verdict": verdict}


async def load_history(store: Store, sources: dict, market, tf: str, settings: Settings,
                       log=print) -> tuple[str | None, list[Candle]]:
    order = [s for s in settings.sources if s in sources and s in market.symbols]
    for name in order:
        try:
            data = await sources[name].fetch_klines(market.symbols[name], tf, HISTORY[tf])
        except SourceError as e:
            log(f"  {market.key} {tf} {name}：{e}")
            continue
        if data:
            return name, data
    return None, []


def _sub_map(small: list[Candle], big_sec: int) -> dict[int, list[Candle]]:
    out: dict[int, list[Candle]] = {}
    for c in small:
        out.setdefault(c.ts - c.ts % big_sec, []).append(c)
    return out


def market_rows(m, hist: dict, settings: Settings, btc_close: dict | None = None,
                btc_h1: dict | None = None) -> tuple[list[dict], dict]:
    """單一市場：hist = {tf: (source, candles)} → (各策略明細列, {(策略, 週期): 交易})。"""
    rows: list[dict] = []
    pooled: dict[tuple[str, str], list[dict]] = {}
    variants: dict = {}
    cool_in: dict = {}
    cool_ctx = None
    now = int(time.time())
    for strategy, tf in BACKTEST_PLAN:
        src, candles = hist.get(tf, (None, []))
        candles = [c for c in candles if c.ts + TF_SECONDS[tf] <= now]
        row = {"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "tf": tf,
               "market": m.key, "source": src, "bars": len(candles)}
        if len(candles) < WARMUP[tf] + 200:
            row.update({"verdict": "資料不足", "note": f"歷史只有 {len(candles)} 根"})
            rows.append(row)
            continue
        start, end = candles[WARMUP[tf]].ts, candles[-1].ts
        cut = int(start + IS_FRACTION * (end - start))
        sub = None
        if tf == "4h" and hist.get("1h", (None, []))[1]:
            sub = _sub_map(hist["1h"][1], TF_SECONDS["4h"])
        sigs = ALL_DETECTORS[strategy](candles)
        flags = EXIT_FLAGS[strategy](candles) if strategy in EXIT_FLAGS else None
        h1 = hist.get("1h", (None, []))[1] if tf == "4h" else None
        if h1:
            h1 = [c for c in h1 if c.ts + 3600 <= now]
        trades = simulate(strategy, candles, tf, settings, sub, market_key=m.key, sigs=sigs, flags=flags,
                          btc_close=btc_close if m.key != "BTC" else {c.ts: c.close for c in candles},
                          h1=h1 or None)
        if STOP_COMPARE:
            for vname in STOP_VARIANTS[1:]:
                vt = simulate(strategy, candles, tf, settings, sub, variant=vname, sigs=sigs, flags=flags, with_grade=False)
                variants.setdefault((strategy, tf, vname), []).extend({**t, "market": m.key} for t in vt)
        row.update({"from": start, "to": end, "cut": cut, **evaluate(trades, cut)})
        wf = wf_detail(trades, start, end, WF_MIN_TOTAL_MARKET)
        row.update({"verdict": wf["verdict"], "wf": wf})
        rows.append(row)
        if tf == "4h":
            cool_in[strategy] = (sigs, flags)
            cool_ctx = (candles, sub)
        pooled[(strategy, tf)] = [{**t, "oos": t["bar_close_ts"] >= cut, "market": m.key,
                                   "strategy": strategy, "tf": tf} for t in trades]
        if tf == "4h" and strategy in HOLD_COMPARE:
            for hold in HOLD_COMPARE[strategy]:
                for mode in ("one", "all"):
                    ht, blocked = hold_trades(strategy, candles, tf, settings, sub, sigs, hold, mode == "one")
                    pooled[("hold", strategy, mode, hold)] = [{**t, "market": m.key} for t in ht] + \
                        [{"blocked": blocked, "market": m.key}]
    if cool_in and cool_ctx:
        pooled.update(cooldown_runs(m.key, cool_in, cool_ctx[0], "4h", settings, cool_ctx[1]))
        # R013（I-041 計分卡、I-042 提前出場）：現行實際規則、1H 逐根重算；只回測，不影響主結果
        h1 = [c for c in hist.get("1h", (None, []))[1] if c.ts + 3600 <= now]
        try:
            from app import r013
            per = {k: v for k, v in cool_in.items() if k not in EXPERIMENTAL}
            bc = btc_close if m.key != "BTC" else {c.ts: c.close for c in cool_ctx[0]}
            bh = btc_h1 if m.key != "BTC" else {c.ts: c.close for c in h1}
            pooled[("r013", m.key, "trades", "-")] = r013.market_study(
                m.key, per, cool_ctx[0], h1, settings, bc, WARMUP["4h"], STOP_CAP_PCT, bh)
            # R014 交易分級（趨勢／位置／入場三項對齊數）：疊在同一批現行實際規則交易上，只回測
            from app import r014
            try:
                r014.tag(pooled[("r013", m.key, "trades", "-")], cool_ctx[0], h1)
            except Exception as e:  # noqa: BLE001
                pooled[("r013", m.key, "r014err", "-")] = [{"error": str(e)[:200]}]
        except Exception as e:  # noqa: BLE001
            pooled[("r013", m.key, "error", "-")] = [{"error": str(e)[:200]}]
    pooled.update(variants)  # 鍵 (策略, 週期, 方案)：止損方案對照用，不進主結果
    return rows, pooled


TRADE_KEYS = ("score", "confirm", "strategy", "tf", "market", "direction", "bar_close_ts", "exit_ts", "net_r", "gross_r",
              "tp1_hit", "best_tp", "ambiguous", "exit_reason", "grade", "grade_v1", "grade_v2",
              "v2_turning", "v2_loc_wide", "oos", "risk_pct", "hold_h")

# ---- 上線前驗證：四道門改前（gates-v1）與改後（gates-v2）對照 ----
WAVE_GAP_SEC = 3 * 86400   # 同市場同方向、與上一筆相隔 ≤ 3 天的訊號視為同一波行情
V1_GRADES = ("A", "B", "C")
V2_GRADES = ("A", "B1", "B2", "C", "空間不足")


def assign_waves(trades: list[dict]) -> dict[int, int]:
    """把所有策略的訊號依「市場＋方向」串成波段：與同波上一筆相隔 ≤ WAVE_GAP_SEC（或還在上一筆持倉內）就算同一波。
    回傳 {id(trade): 波段編號}。同一波的訊號會一起輸贏，不能當獨立樣本。"""
    out: dict[int, int] = {}
    wid = 0
    groups: dict[tuple, list[dict]] = {}
    for t in trades:
        groups.setdefault((t.get("market"), t.get("direction")), []).append(t)
    for g in groups.values():
        g.sort(key=lambda t: t["bar_close_ts"])
        last_end = None
        for t in g:
            if last_end is None or t["bar_close_ts"] > last_end + WAVE_GAP_SEC:
                wid += 1
                last_end = 0
            out[id(t)] = wid
            last_end = max(last_end, t.get("exit_ts") or t["bar_close_ts"], t["bar_close_ts"])
    return out


def _group_stats(ts: list[dict], waves: dict[int, int], months: float) -> dict:
    """一組訊號：筆數、每月筆數、到 TP1 比例、勝率、平均淨 R；以及以「波段」為樣本的 TP1 比例與標準誤。"""
    n = len(ts)
    if n == 0:
        return {"n": 0, "per_month": 0.0, "tp1_rate": None, "win_rate": None, "avg_r": None, "total_r": 0.0,
                "waves": 0, "wave_tp1_rate": None, "wave_se": None}
    tp1 = sum(1 for t in ts if t.get("tp1_hit"))
    wins = sum(1 for t in ts if (t.get("net_r") or 0) > 0)
    rs = [t.get("net_r") or 0.0 for t in ts]
    by_wave: dict[int, list[dict]] = {}
    for t in ts:
        by_wave.setdefault(waves.get(id(t), -id(t)), []).append(t)
    wr = [sum(1 for t in w if t.get("tp1_hit")) / len(w) for w in by_wave.values()]
    k = len(wr)
    p = sum(wr) / k
    se = (sum((x - p) ** 2 for x in wr) / (k - 1) / k) ** 0.5 if k > 1 else None
    return {"n": n, "per_month": round(n / months, 2), "tp1_rate": round(tp1 / n, 4), "win_rate": round(wins / n, 4),
            "avg_r": round(sum(rs) / n, 4), "total_r": round(sum(rs), 4),
            "waves": k, "wave_tp1_rate": round(p, 4), "wave_se": round(se, 4) if se is not None else None}


def _diff(a: dict, b: dict) -> dict:
    """兩組以波段為樣本的 TP1 比例差：差距 > 2 個標準誤且兩組都 ≥ 30 波 → 明顯；否則不明顯。"""
    if not a["waves"] or not b["waves"] or a["wave_se"] is None or b["wave_se"] is None:
        return {"diff": None, "se": None, "clear": False, "why": "樣本不足"}
    d = a["wave_tp1_rate"] - b["wave_tp1_rate"]
    se = (a["wave_se"] ** 2 + b["wave_se"] ** 2) ** 0.5
    enough = a["waves"] >= 30 and b["waves"] >= 30
    clear = enough and se > 0 and d > 2 * se
    why = ("差距超過 2 個標準誤" if clear else
           "波段數不足 30" if not enough else "差距不到 2 個標準誤（可能只是運氣）")
    return {"diff": round(d, 4), "se": round(se, 4), "clear": clear, "why": why}


def prelaunch(trades: list[dict]) -> dict:
    """上線前驗證（使用者 2026-12-09 要求，gates-v2 啟用前必做）：
    ① 改前 A/B/C 與改後 A/B1/B2/C/空間不足 各自到 TP1 的比例（與勝率、平均淨 R）
    ② A 與 B 差異是否明顯；不明顯 → 建議合併為「通過／不通過」
    ③ 門 3 日線區放寬到 1 ATR、轉折初期例外 讓單量增加多少
    ④ 同一波行情只算一個樣本（波段 TP1 比例與標準誤）"""
    waves = assign_waves(trades)
    months = _months(trades)
    v1 = {g: _group_stats([t for t in trades if t.get("grade_v1") == g], waves, months) for g in V1_GRADES}
    v2 = {g: _group_stats([t for t in trades if t.get("grade_v2") == g], waves, months) for g in V2_GRADES}
    all_ = _group_stats(trades, waves, months)
    v1_b = _group_stats([t for t in trades if t.get("grade_v1") == "B"], waves, months)
    v2_b = _group_stats([t for t in trades if t.get("grade_v2") in ("B1", "B2")], waves, months)
    a_vs_b = {"v1": _diff(v1["A"], v1_b), "v2": _diff(v2["A"], v2_b)}
    passed_v1 = [t for t in trades if t.get("grade_v1") in ("A", "B")]
    passed_v2 = [t for t in trades if t.get("grade_v2") in ("A", "B1", "B2")]
    wide = [t for t in trades if t.get("v2_loc_wide") and t.get("grade_v2") in ("A", "B1", "B2")]
    turning = [t for t in trades if t.get("v2_turning") and t.get("grade_v2") in ("A", "B1", "B2")]
    volume = {"v1_ab": _group_stats(passed_v1, waves, months), "v2_ab": _group_stats(passed_v2, waves, months),
              "v1_a": v1["A"], "v2_a": v2["A"],
              "wide_1atr": _group_stats(wide, waves, months), "turning": _group_stats(turning, waves, months)}
    merge = not a_vs_b["v2"]["clear"]
    return {"wave_gap_days": WAVE_GAP_SEC // 86400, "all": all_, "v1": v1, "v2": v2,
            "v1_b": v1_b, "v2_b": v2_b, "a_vs_b": a_vs_b, "volume": volume,
            "suggest_merge": merge,
            "suggestion": ("A 與 B 的到 TP1 比例沒有明顯差異 → 建議合併成「通過／不通過」，不分三級"
                           if merge else "A 明顯優於 B → 保留分級")}


def _months(trades: list[dict]) -> float:
    if not trades:
        return 1.0
    ts = [t["bar_close_ts"] for t in trades]
    return max(1.0, (max(ts) - min(ts)) / (30 * 86400))


def stop_compare(pooled: dict) -> list[dict]:
    """止損方案對照：每個策略在四種止損方案下的筆數、勝率、到 TP1、平均與合計（R，網頁換成 U）、止損中位數、滾動檢驗結論。"""
    out = []
    for strategy, tf in BACKTEST_PLAN:
        base = pooled.get((strategy, tf), [])
        if not base:
            continue
        start = min(t["bar_close_ts"] for t in base)
        end = max(t["bar_close_ts"] for t in base)
        row = {"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "tf": tf, "variants": {}}
        for vname in STOP_VARIANTS:
            ts = base if vname == "現行" else pooled.get((strategy, tf, vname), [])
            ts = [dict(t, status="CLOSED") for t in ts]
            m = summarise(ts)
            rp = sorted(t["risk_pct"] for t in ts if t.get("risk_pct"))
            wf = wf_detail(ts, start, end, WF_MIN_TOTAL)
            row["variants"][vname] = {"n": m["closed"], "win_rate": m["win_rate"], "tp1_rate": m["tp1_rate"],
                                      "avg_r": m["avg_r"], "total_r": m["total_r"],
                                      "sl_median": round(rp[len(rp) // 2], 2) if rp else None,
                                      "sl_max": round(rp[-1], 2) if rp else None, "verdict": wf["verdict"]}
        out.append(row)
    return out


def _grp(ts: list[dict]) -> dict:
    """一組交易（固定倉位口徑）：筆數、勝率、平均與合計（占倉位報酬率，網頁乘倉位）。"""
    rs = [as_ret(t)["net_r"] for t in ts if t.get("net_r") is not None]
    n = len(rs)
    return {"n": n, "win_rate": round(sum(1 for x in rs if x > 0) / n, 4) if n else None,
            "avg": sum(rs) / n if n else None, "total": sum(rs)}


def score_compare(pooled: dict) -> list[dict]:
    """R010 評分與 1H 確認的回測對照：現行（全部訊號）vs 4H 收盤分數分組 vs 1H 確認版 vs 1H 確認＋分數門檻。
    4H 分數不含 1H 確認（最高 89）；「1H 確認＋分數」用 1H 收盤後的分數、進場價＝1H 收盤（與即時門檻相同）。
    資金費率、OI、多空比沒有歷史資料，回測分數不含這幾項（即時有）。"""
    out = []
    for strategy, tf in BACKTEST_PLAN:
        ts = [t for t in pooled.get((strategy, tf), []) if t.get("net_r") is not None]
        if not ts or tf != "4h":
            continue
        conf = [{"net_r": t["confirm"]["net_r"], "risk_pct": t["confirm"]["risk_pct"], "score": t["confirm"].get("score")}
                for t in ts if t.get("confirm") and not t["confirm"].get("skip") and t["confirm"].get("net_r") is not None]
        cs = [c for c in conf if c.get("score") is not None]
        sc = [t for t in ts if t.get("score") is not None]
        from app.strategies import WB_GATES
        gate = WB_GATES.get(strategy)
        live = f"1H 確認＋分數≥{gate}" if gate else "現行（全部）"
        out.append({"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "live_group": live, "groups": {
            "現行（全部）": _grp(ts),
            "4H 分數 ≥85": _grp([t for t in sc if t["score"] >= 85]),
            "4H 分數 <85": _grp([t for t in sc if t["score"] < 85]),
            "1H 確認版": _grp(conf),
            "1H 確認＋分數≥85": _grp([c for c in cs if c["score"] >= 85]),
            "1H 確認＋分數≥90": _grp([c for c in cs if c["score"] >= 90]),
        }})
    return out


LIVE_TP1 = {"vegas_vol": "50", "supertrend": "50", "macd_div": "100"}   # 目前上線規則（F 依有無 TP2 而不同）


def tp1_label(k: str) -> str:
    return {"0": "TP1 不出（只移保本，全部等出場訊號）", "50": "TP1 出 50%", "70": "TP1 出 70%",
            "100": "TP1 全部出場"}[k]


def tp1_compare(pooled: dict) -> list[dict]:
    """TP1 出場比例對照（使用者 2026-12-10）：每個策略、同一批交易、同一段 K 線，只改 TP1 出場比例
    （0%／50%／70%／100%），其餘部位止損移到進場價後等 TP2 或反轉出場。只回測，不影響即時規則。"""
    out = []
    for strategy, tf in BACKTEST_PLAN:
        ts = [t for t in pooled.get((strategy, tf), []) if t.get("tp1_var") and t.get("net_r") is not None]
        if not ts:
            continue
        groups = {}
        live = LIVE_TP1.get(strategy)
        if live is None:   # F：有 TP2 的單出 70%，沒有 TP2 的單 TP1 全出 → 單獨列一行「現行」
            live = "現行"
            groups["現行（有 TP2 的單 TP1 出 70%、其餘 TP1 全出）"] = _grp(ts)
        for f in TP1_FRACS:
            k = str(round(f * 100))
            groups[tp1_label(k) + ("（現行）" if k == live else "")] = _grp([dict(t, net_r=t["tp1_var"][k]) for t in ts])
        n_tp2 = sum(1 for t in ts if t.get("has_tp2"))
        if strategy in EXIT_FLAGS:
            rest = f"其餘止損移到進場價，等{REVERSAL_NAMES[strategy]}或到期"
        elif n_tp2:
            rest = f"其餘止損移到進場價；有 TP2 的 {n_tp2} 筆等 TP2，其他等{REVERSAL_NAMES.get(strategy, '反轉')}或到期"
        else:
            rest = f"其餘止損移到進場價，等{REVERSAL_NAMES.get(strategy, '反轉')}或到期"
        months = _months(ts)
        out.append({"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "tf": tf,
                    "tp1_hits": sum(1 for t in ts if t.get("tp1_hit")), "n_tp2": n_tp2, "rest": rest,
                    "from": min(t["bar_close_ts"] for t in ts), "to": max(t["bar_close_ts"] for t in ts),
                    "months": round(months, 1) if months else None, "markets": len({t.get("market") for t in ts}),
                    "groups": groups})
    return out


def hold_compare(holds: dict) -> list[dict]:
    """最長持有根數對照：每個策略、兩種口徑（同標的一次一筆／全部訊號各自算）× 每個持有根數：
    筆數、勝率、平均、合計（占倉位報酬率，網頁乘倉位）、到期平倉筆數、被前一筆擋掉的訊號數、平均持有小時。"""
    out = []
    for strategy, lens in HOLD_COMPARE.items():
        modes = {}
        for mode in ("one", "all"):
            rows = []
            for hold in lens:
                items = holds.get(("hold", strategy, mode, hold), [])
                ts = [t for t in items if "net_r" in t]
                g = _grp(ts)
                g.update({"hold": hold, "days": round(hold * 4 / 24, 1),
                          "timeout": sum(1 for t in ts if t["exit_reason"] == "TIMEOUT"),
                          "blocked": sum(t["blocked"] for t in items if "blocked" in t),
                          "avg_hold_h": round(sum(t["hold_h"] for t in ts) / len(ts), 1) if ts else None})
                rows.append(g)
            modes[mode] = rows
        if any(r["n"] for r in modes["one"]):
            out.append({"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "tf": "4h",
                        "live_hold": MACD_PARAMS["max_hold_bars"] if strategy == "macd_div" else None, "modes": modes})
    return out


def assemble(rows: list[dict], pooled: dict, settings: Settings) -> dict:
    r013_ts = [t for k, v in pooled.items() if len(k) == 4 and k[0] == "r013" and k[2] == "trades" for t in v]
    r013_err = [t["error"] for k, v in pooled.items() if len(k) == 4 and k[0] == "r013" and k[2] == "error" for t in v]
    r014_err = [t["error"] for k, v in pooled.items() if len(k) == 4 and k[0] == "r013" and k[2] == "r014err" for t in v]
    pooled = {k: v for k, v in pooled.items() if not (len(k) == 4 and k[0] == "r013")}
    holds = {k: v for k, v in pooled.items() if len(k) == 4 and k[0] == "hold"}
    cool = {k: v for k, v in pooled.items() if len(k) == 4 and k[0] == "cool"}
    pooled = {k: v for k, v in pooled.items() if not (len(k) == 4 and k[0] in ("hold", "cool"))}
    variants = {k: v for k, v in pooled.items() if len(k) == 3}
    pooled = {k: v for k, v in pooled.items() if len(k) == 2}
    stops = stop_compare({**pooled, **variants}) if variants else []
    summary = []
    n_markets: dict = {}
    for r in rows:
        if "in_sample" in r:
            n_markets[(r["strategy"], r["tf"])] = n_markets.get((r["strategy"], r["tf"]), 0) + 1
    for strategy, tf in BACKTEST_PLAN:
        trades = pooled.get((strategy, tf), [])
        ins = [t for t in trades if not t["oos"]]
        oos = [t for t in trades if t["oos"]]
        mi, mo = summarise(ins), summarise(oos)
        mrows = [r for r in rows if r["strategy"] == strategy and r["tf"] == tf and "from" in r]
        wf = wf_detail(trades, min((r["from"] for r in mrows), default=0),
                       max((r["to"] for r in mrows), default=1), WF_MIN_TOTAL)
        verdict = user_verdict(len(trades), sum(as_ret(t).get("net_r") or 0 for t in trades))
        old = verdict_detail(ins, oos, MIN_OOS_POOLED)  # 舊的 70／30 檢驗，留作參考
        grades = {}
        from app.state import notify_level
        for gk in ("通知", "不通知"):
            gt = [t for t in trades if notify_level(t.get("grade")) == gk]
            gm = summarise(gt)
            months = _months(trades)
            grades[gk] = {"all": _brief(gm), "oos": _brief(summarise([t for t in gt if t["oos"]])),
                          "per_market_month": round(len(gt) / max(1, months * n_markets.get((strategy, tf), 1)), 2)}
        summary.append({"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "tf": tf,
                        "in_sample": _brief(mi), "out_of_sample": _brief(mo), "verdict": verdict,
                        "strict_verdict": wf["verdict"],
                        "wf": wf, "split_70_30": old, "grades": grades})
    return {"generated_at": int(time.time()), "code_version": CODE_VERSION, "costs": settings.costs.snapshot(),
            "is_fraction": IS_FRACTION, "min_oos": MIN_OOS, "demo": settings.demo_mode,
            "markets": sorted({r["market"] for r in rows}), "rows": rows, "summary": summary,
            "prelaunch": prelaunch([t for ts in pooled.values() for t in ts]),
            "stop_compare": stops,
            "score_compare": score_compare(pooled),
            "tp1_compare": tp1_compare(pooled),
            "hold_compare": hold_compare(holds),
            "cooldown_compare": cooldown_compare(cool),
            "r013": {**_r013_report(r013_ts), "errors": r013_err},
            "r014": {**_r014_report(r013_ts), "errors": r014_err},
            "trades": [_slim(t) for ts in pooled.values() for t in ts]}


def _r013_report(trades: list[dict]) -> dict:
    from app import r013
    names = {k: STRATEGY_NAMES[k] for k, tf in BACKTEST_PLAN if tf == "4h" and k not in EXPERIMENTAL}
    return r013.report(trades, names)


def _r014_report(trades: list[dict]) -> dict:
    from app import r014
    names = {k: STRATEGY_NAMES[k] for k, tf in BACKTEST_PLAN if tf == "4h" and k not in EXPERIMENTAL}
    return r014.report(trades, names)


def _slim(t: dict) -> dict:
    """報告裡的交易明細：小數四捨五入，控制報告大小（1GB 主機）。"""
    d = {}
    for k in TRADE_KEYS:
        v = t.get(k)
        d[k] = round(v, 5) if isinstance(v, float) else v
    return d


def diagnose(rep: dict) -> list[dict]:
    """拆解一次執行的交易明細（不重跑）：頻率、虧損結構、成本占比、分市場／年份、獲利集中度。"""
    from collections import defaultdict
    out = []
    by: dict = defaultdict(list)
    for t in rep.get("trades", []):
        by[(t["strategy"], t["tf"])].append(t)
    n_mk = len(rep.get("markets", [])) or 1
    for (strategy, tf), ts in by.items():
        if not ts:
            continue
        ts = sorted(ts, key=lambda t: t["bar_close_ts"])
        n = len(ts)
        months = _months(ts)
        net = [t["net_r"] for t in ts]
        cost = [t["gross_r"] - t["net_r"] for t in ts]
        losers = [t for t in ts if t["net_r"] < 0]
        stops = [t for t in ts if t["exit_reason"] == "STOP"]
        total = sum(net)
        gross_total = sum(t["gross_r"] for t in ts)
        mk: dict = defaultdict(lambda: [0, 0.0])
        yr: dict = defaultdict(lambda: [0, 0.0])
        for t in ts:
            mk[t["market"]][0] += 1
            mk[t["market"]][1] += t["net_r"]
            y = time.gmtime(t["bar_close_ts"]).tm_year
            yr[y][0] += 1
            yr[y][1] += t["net_r"]
        # 同市場同策略：上一筆出場後多快又進場（< 1 天＝貼著同一位置一直進）
        gaps = []
        last: dict = {}
        for t in ts:
            if t["market"] in last:
                gaps.append(t["bar_close_ts"] - last[t["market"]])
            last[t["market"]] = t["exit_ts"] or t["bar_close_ts"]
        wins = sorted((x for x in net if x > 0), reverse=True)
        top5 = sum(wins[:5])
        risk = [t["risk_pct"] for t in ts if t.get("risk_pct")]
        rs = sorted(risk)
        best_mk = max(mk.items(), key=lambda kv: kv[1][1])
        out.append({
            "strategy": strategy, "strategy_name": STRATEGY_NAMES.get(strategy, strategy), "tf": tf,
            "n": n, "per_market_month": round(n / (months * n_mk), 2),
            "reentry_1d": round(sum(1 for g in gaps if g < 86400) / max(1, len(gaps)), 3),
            "win_rate": round(sum(1 for x in net if x > 0) / n, 3),
            "total_r": round(total, 2), "gross_total_r": round(gross_total, 2),
            "cost_total_r": round(sum(cost), 2), "avg_cost_r": round(sum(cost) / n, 3),
            "avg_loss_r": round(sum(t["net_r"] for t in losers) / len(losers), 3) if losers else None,
            "stop_share": round(len(stops) / n, 3),
            "avg_stop_r": round(sum(t["net_r"] for t in stops) / len(stops), 3) if stops else None,
            "median_risk_pct": rs[len(rs) // 2] if rs else None,
            "exits": {k: sum(1 for t in ts if t["exit_reason"] == k) for k in sorted({t["exit_reason"] for t in ts})},
            "top5_share": round(top5 / total, 2) if total > 0 else None,
            "best_market": best_mk[0], "best_market_share": round(best_mk[1][1] / total, 2) if total > 0 else None,
            "by_market": {k: {"n": v[0], "r": round(v[1], 2)} for k, v in sorted(mk.items())},
            "by_year": {str(k): {"n": v[0], "r": round(v[1], 2)} for k, v in sorted(yr.items())},
        })
    return out


def _merge(pooled: dict, part: dict) -> None:
    for k, v in part.items():
        pooled.setdefault(k, []).extend(v)


def backtest_markets(settings: Settings) -> list:
    """回測的市場範圍：網頁勾選（以 BACKTEST_MARKETS 傳給子行程）；留空＝全部固定＋自選。
    雷達幣名單會變、黃金原油只看圖表，一律不納入。"""
    base = [x for x in MARKETS if x.kind not in ("radar", "chart")]   # 只看圖表的黃金、原油不回測（2026-12-13）
    want = [k.upper() for k in (settings.backtest_markets or ())]
    return [x for x in base if x.key in want] if want else base


def run_all(histories: dict, settings: Settings) -> dict:
    """histories: {(market, tf): (source, candles)} → 報告。純計算。"""
    rows: list[dict] = []
    pooled: dict = {}
    btc = {c.ts: c.close for c in histories.get(("BTC", "4h"), (None, []))[1]}
    btc_h1 = {c.ts: c.close for c in histories.get(("BTC", "1h"), (None, []))[1]}
    for m in backtest_markets(settings):
        hist = {tf: v for (k, tf), v in histories.items() if k == m.key}
        r, p = market_rows(m, hist, settings, btc, btc_h1)
        rows += r
        _merge(pooled, p)
    return assemble(rows, pooled, settings)


def to_markdown(rep: dict) -> str:
    def pct(x):
        return "—" if x is None else f"{x * 100:.0f}%"

    def r(x):
        return "—" if x is None else f"{x:+.2f}"
    t = datetime.fromtimestamp(rep["generated_at"], TAIPEI).strftime("%Y-%m-%d %H:%M")
    out = [f"# 策略驗證報告（{t} 台灣時間）", "",
           f"成本：手續費 {rep['costs']['fee_rate']*100:.3f}%、滑價 {rep['costs']['slippage_rate']*100:.3f}%（單邊），"
           f"資金費率每 8 小時 {rep['costs']['funding_rate_8h']*100:.3f}%。樣本內＝前 {int(rep['is_fraction']*100)}%，樣本外＝後 {100-int(rep['is_fraction']*100)}%。",
           "", "判定：樣本外筆數足夠，且樣本內與樣本外的平均 R（扣成本）都大於 0 才算「通過」。",
           "注意：同時測很多策略與市場，單一市場「通過」可能只是運氣；上線與否以「各策略合計」為準。",
           "", "## 各策略合計（所有市場）", "",
           "| 策略 | 週期 | 樣本內 筆數 | 樣本內 平均R | 樣本外 筆數 | 樣本外 TP1率 | 樣本外 最終勝率 | 樣本外 平均R | 樣本外 最大回撤R | 判定 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for s in rep["summary"]:
        i, o = s["in_sample"], s["out_of_sample"]
        out.append(f"| {s['strategy_name']} | {s['tf']} | {i['closed']} | {r(i['avg_r'])} | {o['closed']} | "
                   f"{pct(o['tp1_rate'])} | {pct(o['win_rate'])} | {r(o['avg_r'])} | {r(o['max_drawdown_r'])} | {s['verdict']} |")
    out += ["", "## 各市場明細", "",
            "| 策略 | 週期 | 市場 | 來源 | 期間 | 樣本內 筆數／平均R | 樣本外 筆數／平均R | 判定 |",
            "|---|---|---|---|---|---|---|---|"]
    for x in rep["rows"]:
        if "in_sample" not in x:
            out.append(f"| {x['strategy_name']} | {x['tf']} | {x['market']} | {x['source'] or '—'} | — | — | — | {x['verdict']}（{x.get('note','')}） |")
            continue
        f = datetime.fromtimestamp(x["from"], TAIPEI).strftime("%Y-%m")
        to = datetime.fromtimestamp(x["to"], TAIPEI).strftime("%Y-%m")
        i, o = x["in_sample"], x["out_of_sample"]
        out.append(f"| {x['strategy_name']} | {x['tf']} | {x['market']} | {x['source']} | {f}～{to} | "
                   f"{i['closed']}／{r(i['avg_r'])} | {o['closed']}／{r(o['avg_r'])} | {x['verdict']} |")
    return "\n".join(out) + "\n"


def record_aborted(store: Store, run_id: str, started: int, trigger: str, reason: str) -> None:
    """中止或失敗的執行只留一筆紀錄，沒有任何結果，不會被拿來驗證。"""
    runs = json.loads(store.get_meta("backtest_runs") or "[]")
    runs.append({"run_id": run_id, "started_at": started, "finished_at": int(time.time()),
                 "trigger": trigger, "code_version": CODE_VERSION, "status": reason,
                 "synthetic": False, "sources": [], "from": None, "to": None, "markets": [],
                 "costs": None, "summary": []})
    store.set_meta("backtest_runs", json.dumps(runs[-30:], ensure_ascii=False))


def _spans(rep: dict) -> dict:
    """各市場 4H 歷史的起訖與年數（上市晚的幣樣本較短，要如實標示）。"""
    out = {}
    for d in rep.get("data", []):
        if d["tf"] == "4h" and d.get("from"):
            out[d["market"]] = {"from": d["from"], "to": d["to"], "bars": d["bars"],
                                "years": round((d["to"] - d["from"]) / (365.25 * 86400), 1)}
    return out


def _append_history(store: Store, rep: dict) -> None:
    """歷次回測摘要（最多 30 筆），方便比較；完整明細只保留最新一次。"""
    runs = json.loads(store.get_meta("backtest_runs") or "[]")
    d4 = [d for d in rep.get("data", []) if d["tf"] == "4h" and d["from"]]
    runs.append({
        "run_id": rep["run_id"], "finished_at": rep["finished_at"], "trigger": rep.get("trigger"),
        "code_version": rep["code_version"], "synthetic": rep.get("synthetic", False),
        "sources": sorted({d["source"] for d in rep.get("data", []) if d["source"]}),
        "from": min((d["from"] for d in d4), default=None), "to": max((d["to"] for d in d4), default=None),
        "markets": rep.get("markets", []), "scope": rep.get("scope", []), "costs": rep.get("costs"),
        "spans": _spans(rep),
        "summary": [{"strategy": x["strategy"], "strategy_name": x["strategy_name"], "tf": x["tf"],
                     "verdict": x["verdict"], "n": x["in_sample"]["closed"] + x["out_of_sample"]["closed"],
                     "total_ret": round(sum(as_ret(t).get("net_r") or 0 for t in rep.get("trades") or []
                                            if t["strategy"] == x["strategy"] and t["tf"] == x["tf"]), 6),
                     "total_r": round((x["in_sample"]["total_r"] or 0) + (x["out_of_sample"]["total_r"] or 0), 3)}
                    for x in rep.get("summary", [])],
    })
    store.set_meta("backtest_runs", json.dumps(runs[-30:], ensure_ascii=False))


async def run_backtest(settings: Settings, store: Store, sources: dict, log=print,
                       progress=None, trigger: str = "手動", inline: bool = False) -> dict:
    """完整驗證回測。progress(文字) 回報進度。結果帶執行編號、資料來源與期間，存成報告。"""
    started = int(time.time())
    run_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime(started))
    # 1H 一定要抓：4H 同 K 線先後判定、評分（1H RSI）與 1H 確認版都要用（ADX 移除後曾漏抓，v0.4.37 修正）
    tfs = sorted({tf for _, tf in BACKTEST_PLAN} | {"1h"})
    rows: list[dict] = []
    pooled: dict = {}
    data_info: list[dict] = []
    markets = backtest_markets(settings)
    btc_close: dict = {}
    btc_h1: dict = {}   # R013 計分卡：同期 BTC 漲跌用 1H 收盤
    if markets and "BTC" not in {m.key for m in markets}:
        # 沒勾 BTC 也要 BTC 收盤（相對強弱評分、R013 對 BTC 超額報酬用），只載入不計算
        from app.markets import MARKET_BY_KEY
        if progress:
            progress("下載 BTC 參考 K 線（相對強弱用，不計入結果）")
        for tf, dst in (("4h", btc_close), ("1h", btc_h1)):
            _, data = await load_history(store, sources, MARKET_BY_KEY["BTC"], tf, settings, log)
            dst.update({c.ts: c.close for c in data})
            del data
    vf_parts: list[dict] = []
    vf_accum: dict[str, set] = {}
    liq_parts: list[dict] = []
    # 一次只把一個市場的歷史放進記憶體（1GB 主機），算完就丟
    for k, m in enumerate(markets, start=1):
        hist = {}
        for tf in tfs:
            if progress:
                progress(f"下載 {m.key} {tf} 歷史 K 線（第 {k}/{len(markets)} 個市場）")
            src, data = await load_history(store, sources, m, tf, settings, log)
            hist[tf] = (src, data)
            data_info.append({"market": m.key, "tf": tf, "source": src, "bars": len(data),
                              "from": data[0].ts if data else None, "to": data[-1].ts if data else None})
            log(f"  {m.key} {tf}：{src or '無資料'}，{len(data)} 根")
        if progress:
            progress(f"計算 {m.key}（第 {k}/{len(markets)} 個市場）")
        if m.key == "BTC":
            btc_close = {c.ts: c.close for c in hist.get("4h", (None, []))[1]}
            btc_h1 = {c.ts: c.close for c in hist.get("1h", (None, []))[1]}
        if inline:  # 獨立子行程：直接算，不開執行緒池（省記憶體）
            r, p = market_rows(m, hist, settings, btc_close, btc_h1)
        else:
            r, p = await asyncio.to_thread(market_rows, m, hist, settings, btc_close, btc_h1)
        rows += r
        _merge(pooled, p)
        try:  # R011 研究（I-033、I-034）：只作參考，不影響策略結果
            c4 = [c for c in hist.get("4h", (None, []))[1] if c.ts + TF_SECONDS["4h"] <= time.time()]
            vf = volflat_study(m.key, c4)
            vf_accum[m.key] = set(vf.pop("accum_close"))
            vf_parts.append(vf)
            if progress:
                progress(f"爆倉密集帶驗證 {m.key}（第 {k}/{len(markets)} 個市場）")
            lq = await liq_history(sources, m, log)
            if lq:
                liq_parts.append(lq)
        except Exception as e:  # noqa: BLE001
            log(f"  {m.key} 研究失敗：{e}")
        del hist
    rep = assemble(rows, pooled, settings)
    rep["studies"] = studies_report(vf_parts, vf_accum, liq_parts, pooled)
    rep.update({"run_id": run_id, "started_at": started, "finished_at": int(time.time()),
                "trigger": trigger, "data": data_info, "scope": [m.key for m in markets],
                "synthetic": settings.demo_mode})
    store.set_meta("backtest_report", json.dumps(rep, ensure_ascii=False))
    _append_history(store, rep)
    os.makedirs(settings.data_dir, exist_ok=True)
    with open(os.path.join(settings.data_dir, "backtest-report.md"), "w", encoding="utf-8") as f:
        f.write(to_markdown(rep))
    return rep


async def liq_history(sources: dict, m, log=print) -> dict | None:
    """爆倉密集帶驗證用：幣安 1H K 線（含主動買入量）＋持倉量歷史（幣安只保留 30 天，分頁抓滿）。"""
    from app.sources.base import get_json, SourceError
    from app.studies import align, liq_study
    src = sources.get("binance")
    if src is None or "binance" not in m.symbols or not hasattr(src, "client"):
        return None
    sym, base = m.symbols["binance"], "https://fapi.binance.com"
    oi: list = []
    end = None
    try:
        for _ in range(3):
            params = {"symbol": sym, "period": "1h", "limit": 500}
            if end:
                params["endTime"] = end
            page = await get_json(src.client, base + "/futures/data/openInterestHist", params)
            if not isinstance(page, list) or not page:
                break
            oi = page + oi
            end = int(page[0]["timestamp"]) - 1
            if len(page) < 500:
                break
            await asyncio.sleep(0.3)
        if not oi:
            return None
        start = int(oi[0]["timestamp"]) - 3600_000
        kl = await get_json(src.client, base + "/fapi/v1/klines",
                            {"symbol": sym, "interval": "1h", "startTime": start, "limit": 1500})
    except SourceError as e:
        log(f"  {m.key} 爆倉驗證資料：{e}")
        return None
    now_ms = time.time() * 1000
    kl = [x for x in kl if int(x[0]) + 3600_000 <= now_ms]
    rows = align(kl, oi)
    return liq_study(m.key, rows)


VF_LOOKBACK = 2   # 訊號 K 線或前 2 根 4H 出現放量不漲，算「有蓄勢」


def studies_report(vf_parts: list[dict], vf_accum: dict, liq_parts: list[dict], pooled: dict) -> dict:
    """R011 兩項研究的回測結果：放量不漲之後的波動、策略交易依有無蓄勢分組、爆倉密集帶的磁吸與反轉。"""
    from app.studies import liq_summary, volflat_summary
    split = []
    for strategy, tf in BACKTEST_PLAN:
        if tf != "4h":
            continue
        ts = [t for t in pooled.get((strategy, tf), []) if t.get("net_r") is not None]
        if not ts:
            continue
        def has(t):  # noqa: E306
            acc = vf_accum.get(t["market"], set())
            return any(t["bar_close_ts"] - j * TF_SECONDS["4h"] in acc for j in range(VF_LOOKBACK + 1))
        yes = [t for t in ts if has(t)]
        no = [t for t in ts if not has(t)]
        split.append({"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy],
                      "groups": {"全部": _grp(ts), "有蓄勢（訊號前 3 根內放量不漲）": _grp(yes), "沒有蓄勢": _grp(no)}})
    vf = volflat_summary(vf_parts) if vf_parts else None
    return {"volflat": vf, "volflat_split": split,
            "liq": liq_summary(liq_parts) if liq_parts else None}


def main() -> None:
    ap = argparse.ArgumentParser(description="策略驗證回測")
    ap.add_argument("--demo", action="store_true", help="使用合成資料（只測流程）")
    ap.add_argument("--worker", action="store_true", help="由網頁服務啟動的子行程：進度以 JSON 行輸出")
    ap.add_argument("--trigger", default="指令列")
    args = ap.parse_args()
    if args.demo:
        os.environ["DEMO_MODE"] = "1"
    settings = load_settings()
    set_watchlist(list(settings.watchlist), settings.max_watchlist)
    store = Store(settings.db_path)
    from app.api import build_sources

    def emit(**kw):
        print(json.dumps(kw, ensure_ascii=False), flush=True)

    async def go():
        async with httpx.AsyncClient(timeout=30) as client:
            if args.worker:
                rep = await run_backtest(settings, store, build_sources(settings, client),
                                         log=lambda t: None, progress=lambda t: emit(progress=t),
                                         trigger=args.trigger, inline=True)
                emit(done=rep["run_id"])
            else:
                rep = await run_backtest(settings, store, build_sources(settings, client),
                                         trigger=args.trigger, inline=True)
                print(to_markdown(rep))

    asyncio.run(go())


if __name__ == "__main__":
    main()


def strategy_verdicts(store: Store) -> dict[str, str]:
    """目前有效（同版本程式、已跑完）的驗證報告中，各策略在主要週期的合計結論。"""
    rep = store.backtest_report()
    if not report_ok(rep):
        return {}
    main_tf = {k: ("1h" if k == "adx_stochrsi" else "4h") for k in STRATEGY_NAMES}
    out = {}
    for x in rep.get("summary", []):
        if x["tf"] != main_tf.get(x["strategy"]):
            continue
        ts = [as_ret(t) for t in rep.get("trades") or [] if t["strategy"] == x["strategy"] and t["tf"] == x["tf"]]
        out[x["strategy"]] = user_verdict(len(ts), sum(t.get("net_r") or 0 for t in ts)) if ts else _sum_verdict(x)
    return out
