"""v0.4.57 止損後冷卻期對照（只回測）：現行列必須與主回測相同，冷卻後被擋掉的訊號不會進場。"""
import os
import time

os.environ.setdefault("DEMO_MODE", "1")

from app import backtest as bt  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.markets import MARKETS  # noqa: E402
from app.sources.demo import synthetic_series  # noqa: E402


def test_cooldown_base_matches_main_and_blocks():
    s = load_settings()
    now = int(time.time())
    m = [x for x in MARKETS if x.kind != "radar"][0]
    hist = {tf: ("demo", synthetic_series(m.key, tf, now)) for tf in ("1h", "4h")}
    rows, pooled = bt.market_rows(m, hist, s)
    rep = bt.assemble(rows, pooled, s)
    cc = {x["strategy"]: x for x in rep["cooldown_compare"]}
    for st, tf in bt.BACKTEST_PLAN:
        if (st, tf) in pooled:
            base = cc[st]["rows"][0]
            assert base["hours"] == 0 and base["n"] == len(pooled[(st, tf)])
    for x in rep["cooldown_compare"]:
        for r in x["rows"][1:]:
            if r["blocked"] == 0:
                assert r["n"] == x["rows"][0]["n"]
    # 冷卻範圍內不得有「止損出場後 N 小時內又進場」的交易
    for key, items in pooled.items():
        if len(key) == 4 and key[0] == "cool" and key[3]:
            ts = sorted((t for t in items if "net_r" in t), key=lambda t: t["bar_close_ts"])
            for a in ts:
                if a["exit_reason"] != "STOP":
                    continue
                for b in ts:
                    if a["exit_ts"] <= b["bar_close_ts"] < a["exit_ts"] + key[3] * 3600:
                        raise AssertionError((key, a, b))
