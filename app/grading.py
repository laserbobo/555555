"""事後評分：訊號在發布時就鎖定（進場、止損、目標、規則版本），之後只用其後的已收盤 K 線判定結果。

保守規則：
- 同一根 K 線同時碰到止損與目標 → 無法判斷先後，一律當作止損，並標記 ambiguous。
- 成本：進出場各計一次手續費＋滑價，持有期間每 8 小時計一次資金費率（保守視為成本）。
"""
from __future__ import annotations

from dataclasses import dataclass

from app.config import CostModel
from app.indicators import Candle

# TP1 出場比例（使用者 2026-12-10：「有 TP2 的單，TP1 一律固定出 70%」，剩下 30% 保本後等 TP2）。
# 只影響有 TP2 的方案 half_tp1_be_tp3；沒有 TP2 的 half_tp1_trail（Vegas、超級趨勢）仍出一半。
TP1_FRAC_WITH_TP2 = 0.7
# 沒有 TP2、但 TP1 出 70% 的方案（使用者 2026-12-31「改70吧」）：只給新的雷達小幣 Vegas 單；其餘規則同 half_tp1_trail。
# 用獨立的方案名稱，已開的 half_tp1_trail 舊單照開倉時的 50% 走完。
RADAR_EXIT_PLAN = "tp1_70_trail"
TP1_FRAC_LEGACY = 0.5   # 舊規則（50%），回測對照用


def tp1_fraction(exit_plan: str | None, tp1_frac: float | None = None) -> float:
    """這個出場方案在 TP1 出幾成（全部出場的方案回傳 1.0）。tp1_frac 覆寫分批出場的方案（只有回測對照會傳）。"""
    if exit_plan in ("full_at_tp1", "full_at_tp2"):
        return 1.0
    if tp1_frac is not None:
        return tp1_frac
    if exit_plan in ("half_tp1_be_tp3", RADAR_EXIT_PLAN):
        return TP1_FRAC_WITH_TP2
    return 0.5


@dataclass
class Outcome:
    status: str = "OPEN"          # OPEN / CLOSED
    tp1_hit: bool = False
    best_tp: int = 0              # 期間最高碰到第幾個目標（0–3）
    exit_ts: int | None = None    # 出場那根 K 線的收盤時間
    exit_reason: str | None = None  # STOP / TP / BE / TIMEOUT
    gross_r: float | None = None
    net_r: float | None = None
    cost_r: float | None = None
    ambiguous: bool = False
    bars_held: int = 0


def grade(direction: str, entry: float, stop: float, tp1: float, tp2: float | None,
          tp3: float | None, exit_plan: str, max_hold_bars: int,
          bars_after: list[Candle], tf_sec: int, costs: CostModel,
          exit_flags: list[bool] | None = None,
          sub_bars: dict[int, list[Candle]] | None = None,
          tp1_frac: float | None = None, flags_after_tp1: bool = False) -> Outcome:
    """exit_flags：與 bars_after 對齊；某根為 True 且部位仍在時，於該根收盤出場（規則出場）。
    sub_bars：{K 線開盤時間: 該根內的小週期 K 線}；同一根同時碰到止損與 TP1 時，用小週期判斷誰先到，
    小週期也分不出來（同一根小 K 線兩個都碰到）才算止損。
    tp1_frac：有 TP2 的方案在 TP1 出場的比例，預設 TP1_FRAC_WITH_TP2（70%）；回測傳 0.5 算舊規則對照。
    flags_after_tp1：True → exit_flags（趨勢反轉出場）只在碰到 TP1 之後才生效（回測對照：原本沒有反轉出場的策略）。"""
    s = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    o = Outcome()
    if risk <= 0:
        o.status, o.exit_reason, o.gross_r, o.net_r = "CLOSED", "INVALID", 0.0, 0.0
        return o

    def reached(c: Candle, level: float | None) -> bool:
        if level is None:
            return False
        return c.high >= level if s > 0 else c.low <= level

    def hit_stop(c: Candle, level: float) -> bool:
        return c.low <= level if s > 0 else c.high >= level

    def r_of(price: float) -> float:
        return s * (price - entry) / risk

    legs: list[tuple[float, float]] = []  # (比例, 出場價)
    remaining = 1.0
    cur_stop = stop
    phase = 1
    for n, c in enumerate(bars_after[:max_hold_bars], start=1):
        o.bars_held = n
        for lvl, idx in ((tp1, 1), (tp2, 2), (tp3, 3)):
            if reached(c, lvl) and not (phase == 1 and hit_stop(c, cur_stop)):
                o.best_tp = max(o.best_tp, idx)
        if phase == 1:
            tgt = tp2 if exit_plan == "full_at_tp2" else tp1  # full_at_tp2：TP1 只提示，到 TP2 全部出場（纏論原版）
            st, tp = hit_stop(c, cur_stop), reached(c, tgt)
            if exit_plan == "full_at_tp2" and reached(c, tp1) and not st:
                o.tp1_hit = True
            if st and tp and sub_bars and c.ts in sub_bars:
                for sc in sub_bars[c.ts]:
                    s_hit, t_hit = hit_stop(sc, cur_stop), reached(sc, tgt)
                    if s_hit:
                        tp = t_hit  # 同一根小 K 也碰到目標 → 仍分不出先後
                        break
                    if t_hit:
                        st = False  # 目標先到
                        break
            if st:
                o.ambiguous = tp
                o.best_tp = 0 if tp else o.best_tp
                legs.append((remaining, cur_stop))
                remaining = 0
                o.exit_reason = "STOP"
            elif tp:
                o.tp1_hit = True
                if exit_plan in ("full_at_tp1", "full_at_tp2"):
                    legs.append((remaining, tgt))
                    remaining = 0
                    o.exit_reason = "TP"
                else:
                    f = tp1_fraction(exit_plan, tp1_frac)
                    legs.append((f, tp1))
                    remaining = 1.0 - f
                    cur_stop = entry
                    phase = 2
                    if f >= 1.0:
                        o.exit_reason = "TP"
                        remaining = 0
                        o.exit_ts = c.ts + tf_sec
                        break
                    if not (exit_flags is not None and n - 1 < len(exit_flags) and exit_flags[n - 1]):
                        continue  # 第二階段從下一根開始，避免同一根內順序不明
        else:
            st = hit_stop(c, cur_stop)
            tp = reached(c, tp3) if exit_plan == "half_tp1_be_tp3" else False
            if st:
                o.ambiguous = tp
                legs.append((remaining, cur_stop))
                remaining = 0
                o.exit_reason = "BE"
            elif tp:
                legs.append((remaining, tp3))  # type: ignore[arg-type]
                remaining = 0
                o.exit_reason = "TP"
        if remaining > 0 and exit_flags is not None and n - 1 < len(exit_flags) and exit_flags[n - 1] \
                and (phase == 2 or not flags_after_tp1):
            legs.append((remaining, c.close))
            remaining = 0
            o.exit_reason = "RULE"
        if remaining == 0:
            o.exit_ts = c.ts + tf_sec
            break
    else:
        if len(bars_after) >= max_hold_bars and remaining > 0:
            last = bars_after[max_hold_bars - 1]
            legs.append((remaining, last.close))
            remaining = 0
            o.exit_reason = "TIMEOUT"
            o.exit_ts = last.ts + tf_sec
            o.bars_held = max_hold_bars

    if remaining > 0:
        o.status = "OPEN"
        return o
    o.status = "CLOSED"
    o.gross_r = sum(w * r_of(px) for w, px in legs)
    side_cost = costs.fee_rate + costs.slippage_rate
    hours = o.bars_held * tf_sec / 3600
    cost_price = entry * side_cost + sum(w * px * side_cost for w, px in legs) \
        + entry * costs.funding_rate_8h * (hours / 8)
    o.cost_r = cost_price / risk
    o.net_r = o.gross_r - o.cost_r
    return o
