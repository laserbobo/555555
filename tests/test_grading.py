from app.config import CostModel
from app.grading import grade
from tests.helpers import TF, c

NOCOST = CostModel(0, 0, 0)


def g(direction, bars_after, plan="full_at_tp1", entry=100.0, stop=90.0, tp1=111.0,
      tp2=None, tp3=None, hold=30, costs=NOCOST):
    return grade(direction, entry, stop, tp1, tp2, tp3, plan, hold, bars_after, TF, costs)


def test_full_tp1_win():
    o = g("LONG", [c(0, 100, 105, 95, 104), c(TF, 104, 112, 103, 110)])
    assert o.status == "CLOSED" and o.exit_reason == "TP" and o.tp1_hit
    assert abs(o.gross_r - 1.1) < 1e-9 and o.exit_ts == 2 * TF and o.bars_held == 2


def test_stop_loss():
    o = g("LONG", [c(0, 100, 101, 89, 90)])
    assert o.exit_reason == "STOP" and abs(o.gross_r + 1) < 1e-9 and not o.tp1_hit


def test_same_bar_is_ambiguous_and_counts_as_stop():
    o = g("LONG", [c(0, 100, 120, 80, 100)])
    assert o.exit_reason == "STOP" and o.ambiguous and abs(o.gross_r + 1) < 1e-9
    assert o.best_tp == 0 and not o.tp1_hit


def test_open_until_enough_bars():
    o = g("LONG", [c(0, 100, 101, 99, 100)], hold=5)
    assert o.status == "OPEN" and o.net_r is None


def test_timeout_exits_at_close():
    o = g("LONG", [c(i * TF, 100, 101, 99, 100.5) for i in range(3)], hold=3)
    assert o.exit_reason == "TIMEOUT" and abs(o.gross_r - 0.05) < 1e-9


def test_short_mirror():
    o = g("SHORT", [c(0, 100, 101, 88, 89)], stop=110.0, tp1=89.0)
    assert o.exit_reason == "TP" and abs(o.gross_r - 1.1) < 1e-9


def test_half_at_tp1_then_breakeven():
    bars = [c(0, 100, 111, 99, 110),   # TP1（1R）出一半
            c(TF, 110, 112, 99, 100)]  # 回到進場價 → 保本
    o = g("LONG", bars, plan="half_tp1_be_tp3", tp1=110.0, tp2=120.0, tp3=130.0, hold=60)
    assert o.exit_reason == "BE" and o.tp1_hit and o.best_tp == 1
    assert abs(o.gross_r - 0.7) < 1e-9  # 有 TP2：TP1 出 70%


def test_half_at_tp1_then_tp3():
    bars = [c(0, 100, 111, 99, 110), c(TF, 110, 125, 105, 124), c(2 * TF, 124, 131, 120, 130)]
    o = g("LONG", bars, plan="half_tp1_be_tp3", tp1=110.0, tp2=120.0, tp3=130.0, hold=60)
    assert o.exit_reason == "TP" and o.best_tp == 3
    assert abs(o.gross_r - 1.6) < 1e-9  # 0.7×1R + 0.3×3R（2026-12-10 起有 TP2 的單 TP1 出 70%）


def test_trail_plan_still_half():
    """沒有 TP2 的方案（Vegas、超級趨勢）仍是 TP1 出一半。"""
    bars = [c(0, 100, 111, 99, 110), c(TF, 110, 112, 99, 100)]
    o = g("LONG", bars, plan="half_tp1_trail", tp1=110.0, tp2=None, tp3=None, hold=60)
    assert o.exit_reason == "BE" and abs(o.gross_r - 0.5) < 1e-9


def test_costs_reduce_r():
    costs = CostModel(fee_rate=0.0005, slippage_rate=0.0002, funding_rate_8h=0.0001)
    o = g("LONG", [c(0, 100, 112, 99, 110)], costs=costs)
    # 進場 100×0.0007 + 出場 111×0.0007 + 資金費率 100×0.0001×(4h/8h)
    expected_cost = (100 * 0.0007 + 111 * 0.0007 + 100 * 0.0001 * 0.5) / 10
    assert abs(o.cost_r - expected_cost) < 1e-12
    assert abs(o.net_r - (1.1 - expected_cost)) < 1e-12
