from app import r013
from app.config import CostModel
from app.indicators import Candle

H = 3600


def flat(n, p=100.0, v=10.0):
    return [Candle(i * H, p, p * 1.001, p * 0.999, p, v) for i in range(n)]


def test_pin_top_flag():
    h = flat(100)
    # 第 90 根：創 72 小時新高後收回很多
    h[90] = Candle(90 * H, 100.0, 110.0, 99.95, 100.5, 10.0)
    f = r013.state_flags(h)
    assert f["pin"][0][90] and not f["pin"][1][90]
    assert not any(f["pin"][0][:90])


def test_dump_and_taker_flags():
    h = flat(100)
    h[80] = Candle(80 * H, 100.0, 100.1, 95.0, 95.5, 50.0, 10.0)   # 爆量長黑、主動買只占 20%
    f = r013.state_flags(h)
    assert f["dump"][0][80] and f["taker"][0][80]
    assert not f["dump"][1][80] and not f["taker"][1][80]
    assert not r013.has_taker(flat(10))


def test_random_base_cost():
    h = [Candle(i * H, 100 + i, 101 + i, 99 + i, 100 + i, 1) for i in range(200)]
    rb = r013.RandomBase(h, CostModel())
    hit_l, ret_l = rb.get("LONG", 5)
    hit_s, _ = rb.get("SHORT", 5)
    assert hit_l == 1.0 and hit_s == 0.0 and ret_l > 0


def test_ignition_and_crowd():
    now = 200 * H + 10
    kl = [[i * H * 1000, "1", "1.01", "0.99", "1", "0", 0, "1000"] for i in range(199)]
    kl.append([199 * H * 1000, "1", "1.2", "1", "1.15", "0", 0, "5000"])   # 最後一根已收盤：+15%、量 5 倍
    kl.append([200 * H * 1000, "1.15", "1.16", "1.14", "1.15", "0", 0, "10"])
    ig = r013.ignition(kl, now)
    assert ig["ignite"] and abs(ig["chg_1h"] - 0.15) < 1e-9 and ig["vol_x"] > 4.9
    cr = r013.crowd({"funding_last": -0.001, "premium": -0.005, "top_ls": 1.3, "oi_24h": 0.02})
    assert cr["score"] == 2


def test_track_and_stats():
    coins = [{"coin": "AAA", "price": 1.0, "ignite_info": {"ignite": True, "chg_1h": 0.12, "vol_x": 4.0},
              "crowd": {"score": 3, "items": []}}]
    ev = r013.track([], coins, {"AAA": 1.0, "BTC": 100.0}, 0)
    assert len(ev) == 1 and ev[0]["kind"] == "ignite_crowd"
    ev = r013.track(ev, coins, {"AAA": 1.1, "BTC": 100.0}, 1800)   # 1 小時內不重複記
    assert len(ev) == 1
    ev = r013.track(ev, [], {"AAA": 1.2, "BTC": 101.0}, 4 * H)
    assert ev[0]["p1h"] == 1.2 and ev[0]["p4h"] == 1.2 and ev[0].get("p24h") is None
    st = {x["kind"]: x for x in r013.ignite_stats(ev, 0.0014)}
    assert st["ignite_crowd"]["p4h"]["n"] == 1 and st["ignite_crowd"]["p4h"]["hit"] == 1.0
    assert st["ignite"]["n"] == 0


def test_exit_compare_and_scorecard_shape():
    t = [{"strategy": "x", "market": "BTC", "direction": "LONG", "entry_ts": i * H, "exit_ts": i * H + 10,
          "net_r": 1.0 if i % 2 else -1.0, "risk_pct": 2.0, "ret": 0.02 if i % 2 else -0.02, "hit": bool(i % 2),
          "rand_hit": 0.4, "rand_ret": 0.0, "btc_ret": 0.01,
          "var": {f"{c}:{m}": 0.5 for c in r013.CONDS for m in r013.MODES}} for i in range(10)]
    rep = r013.report(t, {"x": "X"})
    rows = rep["exit_compare"]["rows"]
    assert rows[0]["strategy"] == "x" and rows[-1]["strategy"] == "all"
    base = rows[0]["rows"][0]
    assert base["n"] == 10 and abs(base["total"]) < 1e-12 and base["h1_n"] + base["h2_n"] == 10
    assert rows[0]["rows"][1]["changed"] == 10
    sc = rep["scorecard"][0]["all"]
    assert sc["hit_rate"] == 0.5 and sc["edge_pp"] == 10.0
