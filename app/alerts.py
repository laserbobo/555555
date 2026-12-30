"""選用的 Telegram 播報（預設關閉）。機密只從環境變數讀取。

v0.4.74（使用者 2026-12-14「把開單訊號同步發到 TG」）：只推「開模擬單」的訊號（params.paper=True），
跟網頁的模擬持倉完全一致；遲到、止損 > 10%、觀察訊號都不推。
只播報「即時」訊號；每則只嘗試一次，結果記錄在 notified 欄位（1=成功、-1=失敗），
不自動重送，避免重複推播。
"""
from __future__ import annotations

import asyncio
import math
from html import escape
import logging
from datetime import datetime

import httpx

from app.config import Settings
from app.metrics import TAIPEI
from app.store import Store
from app.strategies import STRATEGY_NAMES

log = logging.getLogger("alerts")

DISCLAIMER = "此為依固定規則產生的分析提醒，不是投資建議；本系統不下單。"


def _fmt(x: float | None) -> str:
    """價格格式：≥100 兩位小數、≥1 四位；< 1 保留 4 位有效數字（使用者 2026-12-15：MEME 0.0003485 被捨成 0.0003）。"""
    if x is None:
        return "—"
    a = abs(x)
    if a >= 100:
        return f"{x:,.2f}"
    if a >= 1 or a == 0:
        return f"{x:,.4f}"
    return f"{x:.{max(4, 3 - math.floor(math.log10(a)))}f}"


_TICKS: dict = {"raw": None, "map": {}}


def market_ticks(store: Store) -> dict[str, str]:
    """市場 key → 幣安 tickSize（字串）。資料來自小幣雷達每輪抓的 exchangeInfo（存在 meta "ticks"）。"""
    import json
    raw = store.get_meta("ticks")
    if not raw:
        return {}
    if raw != _TICKS["raw"]:
        _TICKS["raw"], _TICKS["map"] = raw, json.loads(raw)
    from app.markets import MARKETS
    by_sym = _TICKS["map"]
    return {m.key: by_sym[m.symbols["binance"]] for m in MARKETS
            if m.symbols.get("binance") in by_sym}


def tick_for(store: Store | None, market_key: str) -> str | None:
    if store is None:
        return None
    try:
        t = market_ticks(store).get(market_key)
        return t or _TICKS["map"].get(f"{market_key}USDT")
    except Exception:  # noqa: BLE001
        return None


def _px(x: float | None, tick: str | None = None) -> str:
    """價格照幣安最小跳動單位（例如 SOL 0.01 → 2 位小數）四捨五入到 tick 的整數倍；沒有 tick 就用 _fmt。只影響顯示。"""
    if x is None or not tick:
        return _fmt(x)
    try:
        from decimal import ROUND_HALF_UP, Decimal
        t = Decimal(tick).normalize()
        if t <= 0:
            return _fmt(x)
        v = (Decimal(repr(x)) / t).quantize(Decimal(1), rounding=ROUND_HALF_UP) * t
        dec = max(0, -t.as_tuple().exponent)
        return f"{v:,.{dec}f}"
    except Exception:  # noqa: BLE001
        return _fmt(x)


def _pnl_pct(sig: dict, price: float) -> str:
    """盈虧方向的百分比（使用者 2026-12-10）：目標 +、止損 −，做多做空一致。"""
    v = (price / sig["entry"] - 1) * 100 * (-1 if sig["direction"] == "SHORT" else 1)
    return f"{'+' if v > 0 else '-' if v < 0 else ''}{abs(v):.{2 if abs(v) < 10 else 1}f}%"


def targets(sig: dict) -> list[tuple[str, float]]:
    """與網頁一致：第二目標在 tp2 或 tp3（模型、MACD 類放 tp3）；兩個都有就列三個。"""
    if sig.get("tp2") and sig.get("tp3"):
        return [("TP1", sig["tp1"]), ("TP2", sig["tp2"]), ("TP3", sig["tp3"])]
    t2 = sig.get("tp2") or sig.get("tp3")
    return [("TP1", sig["tp1"])] + ([("TP2", t2)] if t2 else [])


def _hold_text(sig: dict) -> str:
    h = {"1h": 1, "4h": 4, "1d": 24}.get(sig.get("tf") or "4h")
    n = sig.get("max_hold_bars")
    if not h or not n:
        return ""
    hrs = n * h
    return f"最多持有 {hrs / 24:g} 天" if hrs >= 24 else f"最多持有 {hrs} 小時"


def exit_rule(sig: dict) -> str:
    """TP1 之後怎麼出場（與 app/grading.py 一致）。沒有 TP2 的策略寫出實際規則，不編造價位。"""
    plan, hold, long_ = sig.get("exit_plan"), _hold_text(sig), sig["direction"] != "SHORT"
    tail = f"，{hold}" if hold else ""
    if plan in ("half_tp1_trail", "tp1_70_trail"):
        if sig.get("strategy") == "vegas_vol":
            how = ("收盤跌破 Vegas 隧道下緣（爆量 3 倍當根出，否則 6 根 K 線內收不回隧道上方就出）" if long_
                   else "收盤站上 Vegas 隧道上緣（爆量 3 倍當根出，否則 6 根 K 線內跌不回隧道下方就出）")
        elif sig.get("strategy") == "supertrend":
            how = "超級趨勢翻空的那根收盤" if long_ else "超級趨勢翻多的那根收盤"
        else:
            how = "出場條件觸發的那根收盤"
        return f"沒有 TP2：TP1 出{' 70%' if plan == 'tp1_70_trail' else '一半'}、止損移到進場價，其餘在{how}出場（還沒到 TP1 就觸發則全部出場）{tail}"
    if plan == "full_at_tp1":
        return f"沒有 TP2：到 TP1 全部出場{tail}{'（到期按收盤出場）' if hold else ''}"
    if plan == "half_tp1_be_tp3":
        return f"TP1 出 70%、止損移到進場價，其餘 30% 到 {targets(sig)[-1][0]}{tail}"
    if plan == "full_at_tp2":
        return f"TP1 只提示，到 TP2 全部出場{tail}"
    return ""


def _tp1_share(sig: dict) -> str:
    """使用者 2026-12-14：TP1 那行附上到價出幾成（取自 app/grading.py 的實際規則）。"""
    if sig.get("exit_plan") == "full_at_tp2":
        return "・只提示，不出場"
    from app.grading import tp1_fraction
    return f"・出 {tp1_fraction(sig.get('exit_plan')) * 100:.0f}%"


def _funding_line(sig: dict, flow: dict, position_u: float) -> str:
    """使用者 2026-12-15：通知加資金費率（最新一期、結算間隔、誰付誰、這筆倉位每期約多少 U）。沒資料就不寫。"""
    rate = flow.get("funding_last")
    if rate is None:
        return ""
    h = flow.get("funding_interval_h") or 8
    who = "多方付給空方" if rate > 0 else "空方付給多方" if rate < 0 else "多空互不付"
    line = f"資金費率：{rate * 100:+.4f}%（每 {h:g} 小時結算，{who}）"
    if rate and position_u:
        pays = (rate > 0) == (sig["direction"] == "LONG")
        line += f"・這筆每期{'付' if pays else '收'}約 {abs(rate) * position_u:,.1f} U"
    return line


def format_alert(sig: dict, market_name: str, public_url: str = "", position_u: float = 15000.0,
                 bt: dict | None = None, radar: bool = False, html: bool = False,
                 flow: dict | None = None, tick: str | None = None) -> str:
    word = "🟢 做多" if sig["direction"] == "LONG" else "🔴 做空"
    t = datetime.fromtimestamp(sig["bar_close_ts"], TAIPEI).strftime("%Y-%m-%d %H:%M")
    lines = [f"📣 開單｜{word}｜{market_name}｜{STRATEGY_NAMES.get(sig['strategy'], sig['strategy'])}"
             + ("（雷達小幣・損益另計）" if radar else ""),
             f"訊號時間：{t}（台灣時間，{sig['tf'].upper()} K 線收盤）",
             f"進場參考：{_px(sig['entry'], tick)}",
             f"止損：{_px(sig['stop'], tick)}（{_pnl_pct(sig, sig['stop'])}）"]
    tgts = targets(sig)
    lines += [f"{k}：{_px(v, tick)}（{_pnl_pct(sig, v)}）" + (_tp1_share(sig) if k == "TP1" else "") for k, v in tgts]
    e = sig["entry"]
    if e and position_u:
        # 使用者 2026-12-09：每筆固定倉位（名目，不加槓桿），金額未扣手續費
        lines.append(f"模擬倉位：{position_u:,.0f} U（數量 {_fmt(position_u / e)}）、"
                     f"止損虧 {abs(sig['stop'] - e) / e * position_u:,.0f} U")
        lines.append("到價獲利：" + "、".join(f"{k} +{abs(v - e) / e * position_u:,.0f} U" for k, v in tgts))
    if bt:
        lines.append(f"策略回測：勝率 {bt['win_rate'] * 100:.0f}%・平均每筆 {bt['avg_r'] * position_u:+,.0f} U"
                     f"（{bt['n']} 筆{'，策略整體' if radar else ''}）")
    fr = _funding_line(sig, flow or {}, position_u)
    if fr:
        lines.append(fr)
    p = sig.get("params") or {}
    from app.resonance import line as mtf_line
    ml = mtf_line(p.get("mtf"), sig["direction"])   # I-048：只顯示，不影響推不推
    if ml:
        lines.append(ml)
    from app.cvd import line as cvd_line
    cl = cvd_line(p.get("cvd"))   # 資金流（CVD）：只顯示，不影響推不推；抓不到就不寫
    if cl:
        lines.append(cl)
    # 信心檢查表那行：使用者 2026-12-17「感覺沒啥用」→ 拿掉（2026-12-14 加的）
    lines.append(f"資料來源：{sig['source']}")
    if public_url:
        lines.append(f"詳情：{public_url.rstrip('/')}/#signal-{sig['id']}")
    # 免責說明那行：使用者 2026-12-18 要求拿掉（網頁、Telegram 都不放）
    if html:
        # 使用者 2026-12-14：進場、止損、TP 三行加粗（Telegram HTML，其餘文字一律跳脫）
        bold = set(range(2, 4 + len(tgts)))
        return "\n".join(f"<b>{escape(x, quote=False)}</b>" if i in bold else escape(x, quote=False)
                         for i, x in enumerate(lines))
    return "\n".join(lines)


EXIT_TEXT = {"STOP": "止損出場", "TP": "止盈出場（到最後目標）", "BE": "TP1 後回到進場價・保本出場",
             "TIMEOUT": "持有到期出場", "RULE": "規則出場（收盤觸發出場條件）", "INVALID": "無效"}


def _head(sig: dict, market_name: str) -> str:
    word = "做多" if sig["direction"] == "LONG" else "做空"
    return f"{market_name}｜{STRATEGY_NAMES.get(sig['strategy'], sig['strategy'])}｜{word}"


def format_tp1(sig: dict, market_name: str, position_u: float = 15000.0, tick: str | None = None) -> str:
    e = sig["entry"]
    return "\n".join([f"🎯 TP1 到價｜{_head(sig, market_name)}",
                      f"進場 {_px(e, tick)} → TP1 {_px(sig['tp1'], tick)}（{_pnl_pct(sig, sig['tp1'])}，"
                      f"整筆換算 +{abs(sig['tp1'] - e) / e * position_u:,.0f} U）",
                      f"依規則部分出場，止損移到進場價 {_px(e, tick)}；其餘繼續持有。"])


def format_exit(sig: dict, market_name: str, position_u: float = 15000.0, public_url: str = "",
                tick: str | None = None) -> str:
    from app.metrics import ret_factor
    r = sig.get("exit_reason") or ""
    net = sig.get("net_r")
    u = net * ret_factor(sig) * position_u if net is not None else None
    icon = "⚪" if u is None or abs(u) < 0.5 else "✅" if u > 0 else "❌"
    px = {"STOP": sig["stop"], "BE": sig["entry"]}.get(r)
    if r == "TP":
        px = targets(sig)[-1][1]
    lines = [f"{icon} {EXIT_TEXT.get(r, '出場')}｜{_head(sig, market_name)}",
             f"進場 {_px(sig['entry'], tick)}" + (f" → 出場 {_px(px, tick)}" if px else "")]
    if sig.get("tp1_hit") and r != "TP":
        lines.append("（TP1 已先部分出場）")
    if u is not None:
        lines.append(f"這筆損益：{u:+,.0f} U（{u / position_u * 100:+.2f}%，已扣手續費／滑價／資金費，倉位 {position_u:,.0f} U）")
    if sig.get("exit_ts"):
        lines.append("出場時間：" + datetime.fromtimestamp(sig["exit_ts"], TAIPEI).strftime("%Y-%m-%d %H:%M") + "（台灣時間）")
    if public_url:
        lines.append(f"詳情：{public_url.rstrip('/')}/#signal-{sig['id']}")
    return "\n".join(lines)


class TelegramNotifier:
    def __init__(self, settings: Settings, store: Store):
        self.s = settings
        self.store = store

    @property
    def active(self) -> bool:
        return bool(self.s.alerts_enabled and self.s.telegram_bot_token and self.s.telegram_chat_id)

    def _quota(self) -> bool:
        """資金異動每小時最多 telegram_max_per_hour 則（開單訊號不受限，一則都不漏）。"""
        import time
        now = time.time()
        self._sent = [t for t in getattr(self, "_sent", []) if now - t < 3600]
        if len(self._sent) >= self.s.telegram_max_per_hour:
            return False
        self._sent.append(now)
        return True

    def __call__(self, sig: dict, ctx: dict) -> None:
        """只推開模擬單的即時訊號（與網頁模擬持倉一致）。"""
        if not self.active or sig.get("notified") or sig.get("mode") != "live":
            return
        p = sig.get("params") or {}
        from app.state import MAX_STOP_PCT
        if not p.get("paper") or p.get("trial"):
            self.store.mark_notified(sig["id"], -2)  # 沒開模擬單（觀察）→ 不推；網頁照樣顯示
            return
        if sig.get("entry") and abs(sig["entry"] - sig["stop"]) / sig["entry"] * 100 > MAX_STOP_PCT:
            self.store.mark_notified(sig["id"], -4)  # 止損超過 10%，不推播
            return
        try:
            from app.api import _bt_stats
            bt = _bt_stats(self.store).get(sig["strategy"])
        except Exception:  # noqa: BLE001
            bt = None
        market = ctx["market"]
        try:
            flow = (self.store.market_status().get(market.key) or {}).get("flow") or {}
        except Exception:  # noqa: BLE001
            flow = {}
        text = format_alert(sig, market.name, self.s.public_url, self.s.position_u, bt, html=True, flow=flow,
                            tick=tick_for(self.store, market.key),
                            radar=getattr(market, "kind", "") == "radar" or bool(p.get("radar_paper")))
        asyncio.get_event_loop().create_task(self._send(sig["id"], text, html=True))

    def outcome(self, before: dict, after: dict, market) -> None:
        """v0.4.75（使用者 2026-12-14「止盈、止損出場通知也要」）：開單有推過 TG 的單，TP1 到價、最終出場各推一次。
        已推過的記在 params（tg_tp1／tg_exit），同一筆不重複推。"""
        if not self.active or before.get("notified") != 1:
            return
        p = dict(after.get("params") or {})
        msgs = []
        if after.get("tp1_hit") and not p.get("tg_tp1"):
            p["tg_tp1"] = 1
            if after.get("status") == "OPEN":  # 已經整筆出場的話，直接用出場通知就好
                msgs.append(format_tp1(after, market.name, self.s.position_u, tick_for(self.store, market.key)))
        if after.get("status") != "OPEN" and not p.get("tg_exit"):
            p["tg_exit"] = p["tg_tp1"] = 1
            msgs.append(format_exit(after, market.name, self.s.position_u, self.s.public_url,
                                    tick_for(self.store, market.key)))
        if not msgs:
            return
        self.store.set_params(after["id"], p)  # 先記下來，避免下一輪重複推
        for m in msgs:
            asyncio.get_event_loop().create_task(self._send(after["id"], m, mark=False))

    def flow(self, ev: dict, market) -> None:
        if not self.active or not self.s.alert_flows or not self._quota():
            return
        t = datetime.fromtimestamp(ev["ts"], TAIPEI).strftime("%Y-%m-%d %H:%M")
        lines = [f"💰 資金異動｜{market.name}｜{ev['label']}", f"時間：{t}（台灣時間）",
                 f"現價：{_fmt(ev.get('price'))}", "為什麼留意："]
        lines += [f"・{r}" for r in ev["reasons"]]
        if self.s.public_url:
            lines.append(f"網頁：{self.s.public_url}")
        asyncio.get_event_loop().create_task(self._send(ev["id"], "\n".join(lines), flow=True))

    def trade(self, text: str) -> None:
        """自動下單的進場／出場／跳過／錯誤通知（不受每小時上限、不寫通知欄位）。"""
        if not self.active:
            return
        asyncio.get_event_loop().create_task(self._send(0, text, mark=False))

    async def _send(self, signal_id: int, text: str, flow: bool = False, mark: bool = True,
                    html: bool = False) -> None:
        url = f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage"
        ok = False
        for attempt in range(3):   # 連線失敗或被限速（429）最多再試 2 次（2026-12-19：連發幾則時偶爾失敗）
            wait = 2.0
            try:
                async with httpx.AsyncClient(timeout=15) as c:
                    r = await c.post(url, json={"chat_id": self.s.telegram_chat_id, "text": text,
                                                "disable_web_page_preview": True,
                                                **({"parse_mode": "HTML"} if html else {})})
                j = r.json() if r.content else {}
                ok = r.status_code == 200 and j.get("ok") is True
                if ok or r.status_code not in (429, 500, 502, 503, 504):
                    break
                wait = float((j.get("parameters") or {}).get("retry_after") or 2)
            except (httpx.HTTPError, ValueError):
                ok = False
            if attempt < 2:
                await asyncio.sleep(min(wait, 10))
        if not mark:
            pass
        elif flow:
            self.store.mark_flow_notified(signal_id, 1 if ok else -1)
        else:
            self.store.mark_notified(signal_id, 1 if ok else -1)
        if not ok:
            log.warning("telegram send failed for signal %s", signal_id)


def _bt(store: Store) -> dict:
    try:
        from app.api import _bt_stats
        return _bt_stats(store)
    except Exception:  # noqa: BLE001
        return {}


def _tg(token: str, method: str, **payload) -> httpx.Response:
    return httpx.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=15)


def _chat_id() -> None:
    """python -m app.alerts --chat-id：先在 Telegram 對你的 bot 傳一句話，再執行這個，列出 chat id（token 不用貼到瀏覽器）。"""
    from app.config import load_settings
    s = load_settings()
    if not s.telegram_bot_token:
        print("❌ .env 還沒有 TELEGRAM_BOT_TOKEN")
        return
    r = _tg(s.telegram_bot_token, "getUpdates")
    if r.status_code != 200:
        print(f"❌ 失敗：HTTP {r.status_code}（token 可能貼錯）")
        return
    seen = {}
    for u in r.json().get("result", []):
        m = u.get("message") or u.get("channel_post") or {}
        c = m.get("chat") or {}
        if "id" in c:
            seen[c["id"]] = c.get("title") or c.get("username") or c.get("first_name") or ""
    if not seen:
        print("找不到對話：請先在 Telegram 打開你的 bot，按「開始」或傳一句話，再執行一次。")
    for cid, name in seen.items():
        print(f"TELEGRAM_CHAT_ID={cid}   （{name}）")


def _test(sample: bool = False) -> None:
    """python -m app.alerts --test：送一則測試訊息。加 --sample：再用最近一筆開單訊號的格式送一則（標「範例」）。"""
    from app.config import load_settings
    s = load_settings()
    if not (s.telegram_bot_token and s.telegram_chat_id):
        print("❌ .env 沒有 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID")
        return
    r = _tg(s.telegram_bot_token, "sendMessage", chat_id=s.telegram_chat_id,
            text="✅ 交易情報站測試訊息：Telegram 設定正確")
    ok = r.status_code == 200 and r.json().get("ok") is True
    print("✅ 已送出，請到 Telegram 查看" if ok else f"❌ 失敗：HTTP {r.status_code} {r.text[:200]}")
    if ok and sample:
        from app.markets import MARKET_BY_KEY
        store = Store(s.db_path)
        sigs = [x for x in store.signals(mode="live") if (x.get("params") or {}).get("paper")]
        if not sigs:
            print("還沒有開單訊號可當範例。")
        else:
            x = max(sigs, key=lambda z: z["bar_close_ts"])
            m = MARKET_BY_KEY.get(x["market"])
            text = format_alert(x, m.name if m else x["market"], s.public_url, s.position_u,
                                _bt(store).get(x["strategy"]), bool(m and m.kind == "radar"), html=True,
                               flow=(store.market_status().get(x["market"]) or {}).get("flow") or {},
                               tick=tick_for(store, x["market"]))
            _tg(s.telegram_bot_token, "sendMessage", chat_id=s.telegram_chat_id,
                text="🧪 範例（最近一筆開單訊號，不是新訊號）\n\n" + text, disable_web_page_preview=True,
                parse_mode="HTML")
            print(f"✅ 範例已送出（訊號 #{x['id']}）")
    if ok and not s.alerts_enabled:
        print("提醒：ALERTS_ENABLED 目前是 0，正式播報還沒開。")


if __name__ == "__main__":
    import sys
    if "--chat-id" in sys.argv:
        _chat_id()
    elif "--test" in sys.argv:
        _test(sample="--sample" in sys.argv)
