import asyncio

from app.cvd import compute, line, verdict


def _bars(anchor, closes, buy_frac):
    n = len(closes)
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append((anchor - (n - i) * 3600, prev, c, 100.0, 100.0 * buy_frac))
        prev = c
    return out


A = 1_700_000_000 - 1_700_000_000 % 3600


def test_with_price_long_short():
    bars = _bars(A, [100 + i for i in range(24)], 0.6)
    c = compute(bars, "LONG", A)
    assert c["word"] == "有利" and "同向" in c["text"] and abs(c["ratio"] - 0.2) < 1e-9
    assert compute(bars, "SHORT", A)["word"] == "不利"
    assert line(c) == "資金流：近24小時主動買盤增加，與價格同向（有利）"


def test_divergence_flat_missing():
    v = verdict(-0.1, 0.03, "LONG")
    assert v == {"word": "不利", "text": "價格上漲但主動買盤減少（背離）"}
    assert verdict(-0.1, 0.03, "SHORT")["word"] == "有利"
    assert verdict(0.01, 0.03, "LONG")["word"] == "中性"
    bars = _bars(A, [100] * 24, 0.5)
    assert compute(bars[:-1], "LONG", A) is None      # 少一根（最後一根沒收在訊號收盤）
    assert line(None) is None


def test_engine_attaches_cvd(tmp_path):
    from app.config import Settings
    from app.engine import Engine
    from app.markets import MARKET_BY_KEY
    from app.sources.demo import DemoSource
    from app.store import Store

    now = 1_796_000_000
    s = Settings(data_dir=str(tmp_path), sources=("demo",))
    store = Store(s.db_path)
    calls = []

    async def fake(symbol, direction, anchor):
        calls.append(anchor)
        return {"word": "有利", "text": "x", "ratio": 0.1, "price": 0.01}

    eng = Engine(s, store, {"demo": DemoSource(lambda: now)}, cvd_fetcher=fake, now_fn=lambda: now)
    asyncio.run(eng.scan_all())
    sig = store.signals(market="BTC")[0]
    before = {k: v for k, v in sig["params"].items()}
    with store.conn:
        store.conn.execute("UPDATE signals SET mode='live', bar_close_ts=? WHERE id=?", (now - 600, sig["id"]))
    asyncio.run(eng._attach_mtf(MARKET_BY_KEY["BTC"], now))
    asyncio.run(eng._attach_mtf(MARKET_BY_KEY["BTC"], now))
    assert len(calls) == 1
    after = store.signal(sig["id"])["params"]
    assert after["cvd"]["word"] == "有利"
    assert {k: v for k, v in after.items() if k != "cvd"} == before   # 其他判斷欄位不變
