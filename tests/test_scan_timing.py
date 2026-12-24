import asyncio

from app.api import next_scan_wait
from app.engine import Engine
from app.markets import MARKETS

TF = 4 * 3600
C = 1_797_840_000  # 一根 4H 收盤時間


def test_wakes_right_after_close():
    assert next_scan_wait(C - 100, TF, 300) == 110      # 收盤前 100 秒 → 收盤後 10 秒醒
    assert next_scan_wait(C + 3, TF, 300) == 7          # 剛收盤 3 秒 → 等到 +10 秒


def test_normal_interval_otherwise():
    assert next_scan_wait(C + 45, TF, 300) == 300       # 收盤那輪掃完 → 照舊 5 分鐘
    assert next_scan_wait(C - 1000, TF, 300) == 300


def test_close_watch_sleeps_to_next_close_only():
    assert next_scan_wait(C + 15, TF, TF) == TF - 5     # 剛處理完 → 睡到下一根收盤＋10 秒
    assert next_scan_wait(C - 100, TF, TF) == 110


def _engine(closes):
    eng = Engine.__new__(Engine)
    eng.scan_lock = asyncio.Lock()
    log = []

    async def scan(m):
        log.append(m.key)
        return {"last_bar_close": closes.pop(0)}
    eng.scan_market = scan
    return eng, log


def test_scan_held_reconciles_after_each_market():
    a, b = [m.key for m in MARKETS if m.kind == "core"][:2]
    eng, log = _engine([C, C])

    async def after():
        log.append("reconcile")
    assert asyncio.run(eng.scan_held([a, b, a, "NOPE"], C, after)) == [a, b]
    assert log == [a, "reconcile", b, "reconcile"]


def test_scan_held_retries_until_new_bar():
    a = next(m.key for m in MARKETS if m.kind == "core")
    eng, log = _engine([C - TF, None, C])

    async def after():
        log.append("reconcile")
    assert asyncio.run(eng.scan_held([a], C, after, wait=0)) == [a]
    assert log == [a, a, a, "reconcile"]
    eng, log = _engine([C - TF] * 4)
    assert asyncio.run(eng.scan_held([a], C, after, wait=0)) == []   # 一直抓不到 → 留給排程掃描
