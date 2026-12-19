"""R011（ru7-one）吸收項目：I-031 資金費率週期、I-032 健康檢查、I-033 放量不漲、I-034 爆倉密集帶、I-035 多空比變化。"""
import random

from app.config import Settings
from app.flows import detect_events, funding_summary, ls_trend
from app.health import checks
from app.indicators import Candle
from app.store import Store
from app.studies import (
    bands,
    estimate,
    liq_study,
    liq_summary,
    volflat,
    volflat_at,
    volflat_study,
    volflat_summary,
)

H = 3600


def test_funding_window_by_time_not_count():
    now = 1_000_000
    # 4 小時結算：3 天有 18 筆，每筆 0.01% → 累計 0.18%（舊寫法取 9 筆只得 0.09%）
    rows = [{"fundingTime": (now - i * 4 * H) * 1000, "fundingRate": "0.0001"} for i in range(20)][::-1]
    out = funding_summary(rows, 4, now)
    assert out["funding_n"] == 19 or out["funding_n"] == 18
    assert abs(out["funding_3d"] - 0.0001 * out["funding_n"]) < 1e-12
    assert abs(out["funding_last_8h"] - 0.0002) < 1e-12
    assert abs(out["funding_apr"] - 0.0001 * 6 * 365) < 1e-9


def test_funding_8h_unchanged():
    now = 1_000_000
    rows = [{"fundingTime": (now - i * 8 * H) * 1000, "fundingRate": "0.0001"} for i in range(9)][::-1]
    out = funding_summary(rows, 8, now)
    assert out["funding_last_8h"] == out["funding_last"]


def test_ls_trend_and_reason():
    assert ls_trend(1.2, 1.0) == "加多"
    assert ls_trend(0.9, 1.0) == "減多"
    assert ls_trend(1.01, 1.0) == "持平"
    flow = {"oi_3h": 0.08, "top_ls": 1.3, "top_ls_24h": 1.1, "top_ls_trend": "加多", "retail_ls": 2.0}
    ev = detect_events("crypto", flow, 100.0, 1.0)
    assert any("24h 前 1.10，加多" in r for r in ev[0]["reasons"])


def _bars(vols, closes=None, opens=None):
    out = []
    for i, v in enumerate(vols):
        c = closes[i] if closes else 100.0
        o = opens[i] if opens else 100.0
        out.append(Candle(i * 4 * H, o, max(o, c) * 1.001, min(o, c) * 0.999, c, v))
    return out


def test_volflat_states():
    b = _bars([10, 10, 10, 10, 10, 20])
    assert volflat_at(b, 5)["state"] == "accum"
    b = _bars([10, 10, 10, 10, 10, 20], closes=[100] * 5 + [105])
    assert volflat_at(b, 5)["state"] == "up"
    b = _bars([10, 10, 10, 10, 10, 12])
    assert volflat_at(b, 5)["state"] is None
    assert volflat(b)["ratio"] == 1.2


def test_volflat_study_and_summary():
    random.seed(1)
    vols = [10 + random.random() * 5 if i % 17 else 40 for i in range(300)]
    closes, p = [], 100.0
    for i in range(300):
        p *= 1 + random.uniform(-0.01, 0.01)
        closes.append(p)
    opens = [closes[0]] + closes[:-1]
    st = volflat_study("X", _bars(vols, closes, opens))
    assert st["n"] > 5 and st["accum_close"]
    sm = volflat_summary([dict(st)])
    assert sm["total"]["n"] == st["n"] and sm["total"]["abs_x"] is not None


def test_liq_estimate_bands():
    # OI 一路增加、主動買入占多 → 下方（多單爆倉）比上方多
    rows = [(100.5, 99.5, 100.0, 1000.0, 700.0, 1000.0 + i * 10) for i in range(100)]
    pos = estimate(rows)
    assert abs(sum(pos.values()) - rows[-1][5]) < 1e-6
    b = bands(pos, 100.0)
    assert b["below_usd"] > b["above_usd"]
    assert b["below"] and b["below"][0]["dist"] < 0 and b["above"][0]["dist"] > 0


def test_liq_hit_removes_positions():
    rows = [(100.5, 99.5, 100.0, 1000.0, 500.0, 1000.0)] * 5 + [(100.5, 50.0, 100.0, 1000.0, 500.0, None)]
    pos = estimate(rows)
    assert not any(k[0] == "L" for k in pos)   # 大跌到 50 → 所有多單估計都爆掉


def test_liq_study_runs():
    random.seed(2)
    rows, p, oi = [], 100.0, 1000.0
    for _ in range(330):
        p *= 1 + random.uniform(-0.006, 0.006)
        oi *= 1 + random.uniform(-0.01, 0.012)
        rows.append((p * 1.004, p * 0.996, p, 1000.0, random.uniform(400, 600), oi))
    st = liq_study("X", rows)
    assert st["n"] > 0
    s = liq_summary([st])
    assert s["total"]["n"] == st["n"]


def test_health_checks(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    s = Settings(data_dir=str(tmp_path), demo_mode=True)
    h = checks(store, s, 1_000_000, 4 * H)
    assert h["status"] == "error" and any(c["id"] == "scan" for c in h["checks"])
    store.set_meta("last_scan", str(1_000_000 - 60))
    from app.markets import MARKETS
    for m in MARKETS:
        store.set_market_status(m.key, {"state": "OK", "source": "demo", "last_bar_close": 1_000_000 - H}, 1_000_000)
    h = checks(store, s, 1_000_000, 4 * H)
    assert all(c["status"] != "error" for c in h["checks"])
