"""v0.4.47：通知與網頁都要寫出 TP2；沒有 TP2 的策略寫出出場規則，不編造價位。"""
from app.alerts import exit_rule, format_alert, targets


def _sig(**kw):
    s = {"id": 1, "strategy": "macd_div", "direction": "LONG", "tf": "4h", "bar_close_ts": 1_700_000_000,
         "entry": 100.0, "stop": 95.0, "tp1": 105.5, "tp2": None, "tp3": None, "exit_plan": "full_at_tp1",
         "max_hold_bars": 30, "reasons": ["x"], "source": "binance"}
    s.update(kw)
    return s


def test_model_second_target_in_tp3_shown_as_tp2():
    s = _sig(strategy="model_f", tp3=110.0, exit_plan="half_tp1_be_tp3", max_hold_bars=60)
    assert targets(s) == [("TP1", 105.5), ("TP2", 110.0)]
    t = format_alert(s, "BTC")
    assert "TP2：110.00（+10.0%）" in t and "TP3" not in t
    # 使用者 2026-12-14：出場規則與「為什麼」太繁瑣，TG 不再顯示
    assert "出場：" not in t and "為什麼" not in t
    assert "TP1 出 70%" in exit_rule(s) and "其餘 30% 到 TP2" in exit_rule(s)


def test_short_pct_is_pnl_direction():
    s = _sig(direction="SHORT", stop=105.0, tp1=94.5)
    t = format_alert(s, "BTC")
    assert "止損：105.00（-5.00%）" in t and "TP1：94.5000（+5.50%）" in t


def test_no_tp2_rules():
    assert exit_rule(_sig()).startswith("沒有 TP2：到 TP1 全部出場，最多持有 5 天")
    v = exit_rule(_sig(strategy="vegas_vol", exit_plan="half_tp1_trail", max_hold_bars=180))
    assert "沒有 TP2" in v and "Vegas 隧道下緣" in v and "30 天" in v
    st = exit_rule(_sig(strategy="supertrend", direction="SHORT", exit_plan="half_tp1_trail", max_hold_bars=180))
    assert "超級趨勢翻多" in st
    assert "\nTP2：" not in format_alert(_sig(strategy="supertrend", exit_plan="half_tp1_trail"), "BTC")


def test_open_trade_alert_fixed_position_and_backtest_line():
    t = format_alert(_sig(), "BTC", position_u=15000, bt={"win_rate": 0.55, "avg_r": 0.01, "n": 120})
    assert "📣 開單" in t and "止損虧 750 U" in t and "TP1 +825 U" in t
    assert "勝率 55%・平均每筆 +150 U（120 筆）" in t


class _Store:
    def __init__(self):
        self.marks = {}

    def mark_notified(self, i, v):
        self.marks[i] = v


def test_notifier_sends_only_paper_live_signals(monkeypatch):
    from types import SimpleNamespace
    from app.alerts import TelegramNotifier
    s = SimpleNamespace(alerts_enabled=True, telegram_bot_token="x", telegram_chat_id="1", telegram_max_per_hour=60,
                        public_url="", position_u=15000)
    st = _Store()
    n = TelegramNotifier(s, st)
    sent = []
    monkeypatch.setattr("app.alerts.asyncio.get_event_loop",
                        lambda: SimpleNamespace(create_task=lambda c: (sent.append(1), c.close())))
    m = SimpleNamespace(key="BTC", name="BTC", kind="core")
    n(_sig(id=1, mode="live", params={"paper": False}), {"market": m})
    n(_sig(id=2, mode="late", params={"paper": True}), {"market": m})
    n(_sig(id=3, mode="live", stop=80.0, params={"paper": True}), {"market": m})
    assert st.marks == {1: -2, 3: -4} and not sent
    n(_sig(id=4, mode="live", params={"paper": True}), {"market": m})
    assert sent == [1]


def test_outcome_pushes_tp1_then_exit_once(monkeypatch):
    from types import SimpleNamespace
    from app.alerts import TelegramNotifier
    s = SimpleNamespace(alerts_enabled=True, telegram_bot_token="x", telegram_chat_id="1", telegram_max_per_hour=60,
                        public_url="", position_u=15000)
    st = _Store()
    st.params = {}
    st.set_params = lambda i, p: st.params.update({i: p})
    n = TelegramNotifier(s, st)
    sent = []

    def task(c):
        sent.append(c.cr_frame.f_locals["text"])
        c.close()
    monkeypatch.setattr("app.alerts.asyncio.get_event_loop", lambda: SimpleNamespace(create_task=task))
    m = SimpleNamespace(key="BTC", name="BTC", kind="core")
    base = _sig(id=9, notified=1, params={"paper": True}, status="OPEN", tp1_hit=0)
    n.outcome({**base, "notified": 0}, {**base, "tp1_hit": 1}, m)
    assert not sent  # 開單沒推過 → 出場也不推
    n.outcome(base, {**base, "tp1_hit": 1}, m)
    assert len(sent) == 1 and "TP1 到價" in sent[0]
    after = {**base, "tp1_hit": 1, "status": "CLOSED", "exit_reason": "BE", "net_r": -0.02, "params": st.params[9]}
    n.outcome(base, after, m)
    assert len(sent) == 2 and "保本出場" in sent[1] and "TP1 已先部分出場" in sent[1]
    n.outcome(base, {**after, "params": st.params[9]}, m)
    assert len(sent) == 2
    stop = {**base, "status": "CLOSED", "exit_reason": "STOP", "net_r": -1.05}
    n.outcome(base, stop, m)
    assert "❌ 止損出場" in sent[2] and "出場 95.0000" in sent[2] and "-788 U" in sent[2]


def test_alert_shows_confidence_checklist_line():
    checks = [{"ok": i < 2} for i in range(8)]
    t = format_alert(_sig(params={"checks": checks, "score": 2, "confidence": "低"}), "BTC")
    assert "信心檢查表（2/8，低）" in t


def test_html_bolds_entry_stop_targets_and_escapes():
    t = format_alert(_sig(tp3=110.0, exit_plan="half_tp1_be_tp3"), "A<B", html=True)
    ls = t.split("\n")
    assert ls[2] == "<b>進場參考：100.00</b>" and ls[3].startswith("<b>止損：") and ls[4].startswith("<b>TP1：")
    assert ls[5].startswith("<b>TP2：") and not ls[6].startswith("<b>")
    assert "A&lt;B" in ls[0]


def test_tp1_line_shows_exit_share():
    assert "TP1：105.50（+5.50%）・出 100%" in format_alert(_sig(), "BTC")
    assert "・出 70%" in format_alert(_sig(tp3=110.0, exit_plan="half_tp1_be_tp3"), "BTC")
    assert "・出 50%" in format_alert(_sig(strategy="vegas_vol", exit_plan="half_tp1_trail"), "BTC")


def test_html_bolds_confidence_line():
    checks = [{"ok": True}] * 5
    t = format_alert(_sig(params={"checks": checks, "score": 5, "confidence": "高"}), "BTC", html=True)
    assert "<b>信心檢查表（5/5，高）</b>" in t


def test_funding_line():
    t = format_alert(_sig(), "BTC", flow={"funding_last": 0.0001, "funding_interval_h": 8})
    assert "資金費率：+0.0100%（每 8 小時結算，多方付給空方）・這筆每期付約 1.5 U" in t
    t = format_alert(_sig(direction="SHORT", stop=105.0, tp1=94.5), "BTC", flow={"funding_last": 0.0001, "funding_interval_h": 4})
    assert "每 4 小時結算" in t and "每期收約 1.5 U" in t
    assert "資金費率" not in format_alert(_sig(), "BTC")


def test_small_price_keeps_significant_digits():
    t = format_alert(_sig(direction="SHORT", entry=0.0003485, stop=0.0003803, tp1=0.0003167), "MEME")
    assert "進場參考：0.0003485" in t and "止損：0.0003803" in t and "TP1：0.0003167" in t


def test_price_follows_binance_tick():
    from app.alerts import _px
    assert _px(55.85, "0.0100") == "55.85" and _px(58.4492, "0.010") == "58.45" and _px(52.9909, "0.01") == "52.99"
    assert _px(0.0003485, "0.0000001") == "0.0003485" and _px(0.00034856, "0.0000001") == "0.0003486"
    assert _px(1.234, None) == "1.2340"
    t = format_alert(_sig(entry=55.85, stop=58.4492, tp1=52.9909, direction="SHORT"), "SOL", tick="0.0100")
    assert "進場參考：55.85" in t and "止損：58.45（-4.65%）" in t and "TP1：52.99（+5.12%）" in t


def test_market_ticks_from_meta():
    import json
    from app.alerts import market_ticks, tick_for

    class S:
        def get_meta(self, k):
            return json.dumps({"SOLUSDT": "0.0100", "MEMEUSDT": "0.0000001"})
    assert market_ticks(S())["SOL"] == "0.0100"
    assert tick_for(S(), "MEME") == "0.0000001"
