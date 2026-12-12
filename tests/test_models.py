"""R009 六大模型：共用工具與各模型在構造情境下會觸發、且不看未來。"""
from app.indicators import Candle
from app.models import MODELS, pivots, reaction, targets
from app.sources.demo import synthetic_series
from tests.helpers import TF, c


def test_pivot_confirmed_only_after_right_side():
    cs = [c(i * TF, 10, h, 9, 10) for i, h in enumerate([11, 12, 13, 15, 12, 11, 10, 11])]
    highs, _ = pivots(cs, 3)
    assert highs == [(6, 3, 15)]  # 第 3 根的高點要到第 6 根才確認


def test_reaction_types():
    prev = c(0, 105, 106, 99, 100)
    pin = c(TF, 101, 102, 95, 101.5)   # 長下影線、收在支撐 100 之上
    assert reaction(pin, prev, 100.0, "LONG", 2.0, 0.25) == "收下影線（收針）"
    engulf = c(TF, 99.5, 106, 99.4, 105.5)
    assert reaction(engulf, prev, 100.0, "LONG", 2.0, 0.25) == "多頭吞沒"
    below = c(TF, 99, 100, 97, 98)     # 收在支撐下方：不是有效反應
    assert reaction(below, prev, 100.0, "LONG", 2.0, 0.25) is None


def test_targets_nearest_must_clear_min_r():
    # 最近目標只有 0.5R → 不進場
    assert targets(100, 90, "LONG", [(105, "前高"), (130, "遠")], 1.0) == []
    t = targets(100, 90, "LONG", [(130, "遠"), (112, "前高"), (95, "反向")], 1.0)
    assert [p for p, _ in t] == [112, 130]


def test_models_run_and_are_causal():
    cs = synthetic_series("BTC", "4h", 1_790_000_000)[-1500:]
    for key, fn in MODELS.items():
        sigs = fn(cs)
        for s in sigs:
            assert s.strategy == key and s.strategy_version == "r009-v2"
            risk = abs(s.entry - s.stop)
            assert risk > 0 and abs(s.tp1 - s.entry) >= risk * 1.499
            assert s.entry * 0.0014 <= 0.15 * risk + 1e-9  # 成本不超過風險 15%
            assert (s.stop < s.entry < s.tp1) if s.direction == "LONG" else (s.stop > s.entry > s.tp1)
        # 因果性：只用前段資料算出的訊號，必須和用全部資料算出的同一段完全相同
        cut = len(cs) - 100
        early = {(s.bar_index, s.direction, round(s.stop, 6)) for s in fn(cs[:cut]) if s.bar_index < cut}
        late = {(s.bar_index, s.direction, round(s.stop, 6)) for s in sigs if s.bar_index < cut}
        assert early == late, key


def _flat(n, price=100.0, start=0):
    return [Candle((start + i) * TF, price, price + 1, price - 1, price, 1.0) for i in range(n)]


def test_model_c_second_test_short():
    from app.models import detect_model_c
    cs = _flat(30)
    # 一測：高點 110，之後回落
    seq = [(100, 105, 99, 104), (104, 110, 103, 106), (106, 107, 101, 102), (102, 103, 99, 100),
           (100, 101, 97, 98), (98, 99, 96, 97), (97, 99, 95, 96), (96, 98, 95, 97), (97, 100, 96, 99),
           (99, 104, 98, 103), (103, 107, 102, 106),
           (106, 110.3, 105.5, 106.5)]  # 二測：碰 110 後長上影線收回
    for k, (o, h, low, cl) in enumerate(seq):
        cs.append(Candle((30 + k) * TF, o, h, low, cl, 1.0))
    sigs = [s for s in detect_model_c(cs) if s.bar_index == len(cs) - 1]
    assert sigs and sigs[0].direction == "SHORT" and sigs[0].stop > 110


def test_v2_stop_at_least_min_atr_and_one_signal_per_level():
    from app.indicators import atr
    from app.models import PARAMS, detect_model_a, detect_model_b, detect_model_c
    cs = synthetic_series("ETH", "4h", 1_790_000_000)[-3000:]
    av = atr(cs, PARAMS["atr"])
    for fn in (detect_model_a, detect_model_b, detect_model_c):
        for s in fn(cs):
            assert abs(s.entry - s.stop) >= PARAMS["min_risk_atr"] * av[s.bar_index] * 0.999
    # A：同方向同一個日線關鍵位在 level_once 根內只出一次
    seen = {}
    for s in detect_model_a(cs):
        lv = s.reasons[0]
        if (s.direction, lv) in seen:
            assert s.bar_index - seen[(s.direction, lv)] >= PARAMS["level_once"]
        seen[(s.direction, lv)] = s.bar_index
