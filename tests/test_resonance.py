from app.resonance import compute, position_tag


def _bars(closes, anchor):
    n = len(closes)
    return [(anchor - (n - i) * 1800, c) for i, c in enumerate(closes)]


def test_all_up_long():
    anchor = 1_700_000_000 - 1_700_000_000 % 1800
    bars = _bars([100, 101, 102, 103, 104, 105, 106, 107, 108, 109], anchor)
    oi = [(anchor - k * 1800, 1000 - k * 10) for k in range(10)]
    m = compute(bars, oi, "LONG", anchor)
    assert m["n"] == 4 and m["of"] == 4
    assert m["tag"] == "新多增倉" and m["oi_chg"] > 0
    assert compute(bars, oi, "SHORT", anchor)["n"] == 0


def test_mixed_and_missing():
    anchor = 1_700_000_000 - 1_700_000_000 % 1800
    bars = _bars([100, 100, 100, 100, 100, 100, 100, 100, 101, 100.5], anchor)
    m = compute(bars, [], "LONG", anchor)
    assert m["chg"]["30m"] < 0 and m["chg"]["4h"] > 0
    assert m["n"] == 3 and "tag" not in m
    assert compute(bars[:-1], [], "LONG", anchor) is None   # 最後一根沒收在訊號收盤時間


def test_tags():
    assert position_tag(-0.01, 0.02) == "新空增倉"
    assert position_tag(0.01, -0.02) == "空頭平倉"
    assert position_tag(-0.01, -0.02) == "多頭平倉"


def test_engine_attaches_mtf_only_to_fresh_live(tmp_path):
    import asyncio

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
        calls.append((symbol, anchor))
        return {"n": 3, "of": 4, "chg": {}, "lead": "1h", "at": anchor}

    eng = Engine(s, store, {"demo": DemoSource(lambda: now)}, mtf_fetcher=fake, now_fn=lambda: now)
    asyncio.run(eng.scan_all())
    sig = store.signals(market="BTC")[0]
    with store.conn:
        store.conn.execute("UPDATE signals SET mode='live', bar_close_ts=? WHERE id=?", (now - 600, sig["id"]))
    asyncio.run(eng._attach_mtf(MARKET_BY_KEY["BTC"], now))
    asyncio.run(eng._attach_mtf(MARKET_BY_KEY["BTC"], now))   # 已附上就不再抓
    assert len(calls) == 1
    assert store.signal(sig["id"])["params"]["mtf"]["n"] == 3


def test_note_and_tg_line():
    from app.resonance import line, note
    assert note({"tag": "新多增倉"}, "LONG") == "有利"
    assert note({"tag": "新多增倉"}, "SHORT") == "不利"
    assert note({"tag": "空頭平倉"}, "LONG") == "順向但較虛"
    assert note({"tag": "多頭平倉"}, "LONG") == "逆向但較虛"
    assert note({"tag": "多頭平倉"}, "SHORT") == "順向但較虛"
    assert line({"n": 3, "of": 4, "tag": "新空增倉"}, "SHORT") == "多周期共振：3/4・新空增倉（有利）"
    assert line({"n": 2, "of": 4}, "LONG") == "多周期共振：2/4"
    assert line(None, "LONG") is None
