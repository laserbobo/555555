from app.indicators import atr, ema, macd_hist
from tests.helpers import bars


def test_ema_seed_and_constant_series():
    vals = [10.0] * 30
    e = ema(vals, 5)
    assert e[:4] == [None] * 4
    assert all(abs(x - 10.0) < 1e-12 for x in e[4:])


def test_ema_known_values():
    e = ema([1, 2, 3, 4, 5], 3)
    assert e[2] == 2.0
    assert abs(e[3] - 3.0) < 1e-12 and abs(e[4] - 4.0) < 1e-12


def test_atr_constant_range():
    b = bars([100.0] * 30, spread=1.0)
    a = atr(b, 14)
    assert a[12] is None
    assert abs(a[-1] - 2.0) < 1e-9


def test_macd_hist_zero_on_flat():
    h = macd_hist([50.0] * 80)
    assert all(v is None or abs(v) < 1e-12 for v in h)
    assert h[-1] is not None
