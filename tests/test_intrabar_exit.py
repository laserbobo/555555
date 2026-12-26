"""使用者 2026-12-17：止盈／止損一碰到就判定出場（用還沒收完那根的高低點），不等 4H 收盤。"""
from app.config import Settings
from app.engine import Engine, forming_bar
from app.store import Store
from tests.helpers import c

TF = 4 * 3600
T0 = 1_796_000_000 - 1_796_000_000 % TF


def _eng(tmp_path, now):
    s = Settings(data_dir=str(tmp_path))
    return Engine(s, Store(s.db_path), {}, now_fn=lambda: now)


class Saver:
    def __init__(self):
        self.out = None

    def update_outcome(self, sid, o):
        self.out = o


def _sig(plan="full_at_tp1", tp2=None):
    return {"id": 1, "bar_ts": T0, "direction": "SHORT", "entry": 55.85, "stop": 58.0, "tp1": 52.99,
            "tp2": tp2, "tp3": None, "exit_plan": plan, "max_hold_bars": 30}


def _run(tmp_path, forming, now, plan="full_at_tp1", tp2=None, flags=None):
    eng = _eng(tmp_path, now)
    eng.store = Saver()
    closed = [c(T0, 56, 56.2, 55.7, 55.85), c(T0 + TF, 55.85, 56.0, 54.0, 54.5)]
    eng._grade(_sig(plan, tp2), closed, {b.ts: i for i, b in enumerate(closed)}, now, flags, TF, None, forming)
    return eng.store.out


def test_forming_bar_picks_only_the_next_unclosed_bar():
    closed = [c(T0, 1, 1, 1, 1)]
    nxt = c(T0 + TF, 1, 1, 1, 1)
    assert forming_bar([closed[0], nxt], closed, TF, T0 + TF + 60) is nxt
    assert forming_bar([closed[0], nxt], closed, TF, T0 + 2 * TF) is None  # 已收盤
    assert forming_bar(closed, closed, TF, T0 + TF + 60) is None


def test_tp_touched_inside_unclosed_bar_exits_now_at_tp_price(tmp_path):
    now = T0 + 2 * TF + 2 * 3600 + 900
    out = _run(tmp_path, c(T0 + 2 * TF, 54.5, 54.6, 52.91, 53.9), now)
    assert out["status"] == "CLOSED" and out["exit_reason"] == "TP"
    assert out["exit_ts"] == now
    ref = _run(tmp_path, None, now)
    assert ref["status"] == "OPEN"
    # 等收盤後判定的損益與提早判定完全相同
    closed_later = _eng(tmp_path, now)
    closed_later.store = Saver()
    bars = [c(T0, 56, 56.2, 55.7, 55.85), c(T0 + TF, 55.85, 56.0, 54.0, 54.5), c(T0 + 2 * TF, 54.5, 54.6, 52.91, 53.9)]
    closed_later._grade(_sig(), bars, {b.ts: i for i, b in enumerate(bars)}, now, None, TF, None, None)
    assert abs(closed_later.store.out["net_r"] - out["net_r"]) < 1e-12


def test_not_touched_stays_open(tmp_path):
    out = _run(tmp_path, c(T0 + 2 * TF, 54.5, 54.6, 53.5, 53.9), T0 + 2 * TF + 600)
    assert out["status"] == "OPEN" and not out["tp1_hit"]


def test_tp1_partial_touch_is_reported(tmp_path):
    out = _run(tmp_path, c(T0 + 2 * TF, 54.5, 54.6, 52.9, 53.9), T0 + 2 * TF + 600,
               plan="half_tp1_trail")
    assert out["status"] == "OPEN" and out["tp1_hit"] == 1


def test_rule_exit_still_waits_for_close(tmp_path):
    # 反轉出場旗標只對已收盤的 K 線有值；未收完那根不會觸發 RULE
    out = _run(tmp_path, c(T0 + 2 * TF, 54.5, 54.6, 53.5, 53.9), T0 + 2 * TF + 600, flags=([False] * 2, [False] * 2))
    assert out["status"] == "OPEN"
