from app.metrics import summarise


def s(exit_ts, net, tp1=False, best=0, status="CLOSED"):
    return {"status": status, "exit_ts": exit_ts, "net_r": net, "gross_r": net, "tp1_hit": tp1,
            "best_tp": best, "ambiguous": False}


def test_summary_and_drawdown():
    rows = [s(1, 1.0, True, 1), s(2, -1.0), s(3, -1.0), s(4, 2.0, True, 3), s(None, None, status="OPEN")]
    m = summarise(rows)
    assert m["closed"] == 4 and m["open"] == 1
    assert m["tp1_rate"] == 0.5 and m["win_rate"] == 0.5
    assert m["total_r"] == 1.0 and m["max_drawdown_r"] == -2.0
    assert m["tp3"] == 1 and m["small_sample"] is True
    assert [p["r"] for p in m["equity"]] == [1.0, 0.0, -1.0, 1.0]


def test_empty():
    m = summarise([])
    assert m["closed"] == 0 and m["win_rate"] is None and m["equity"] == []
