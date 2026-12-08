"""選用的 Telegram 播報（預設關閉）。機密只從環境變數讀取。

只播報「即時」訊號；每則只嘗試一次，結果記錄在 notified 欄位（1=成功、-1=失敗），
不自動重送，避免重複推播。
"""
from __future__ import annotations

import asyncio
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
    if x is None:
        return "—"
    return f"{x:,.2f}" if abs(x) >= 100 else f"{x:,.4f}"


def format_alert(sig: dict, market_name: str, public_url: str = "") -> str:
    word = "🟢 做多" if sig["direction"] == "LONG" else "🔴 做空"
    t = datetime.fromtimestamp(sig["bar_close_ts"], TAIPEI).strftime("%Y-%m-%d %H:%M")
    lines = [f"{word}｜{market_name}｜{STRATEGY_NAMES.get(sig['strategy'], sig['strategy'])}",
             f"訊號時間：{t}（台灣時間，{sig['tf'].upper()} K 線收盤）",
             f"進場參考：{_fmt(sig['entry'])}",
             f"止損：{_fmt(sig['stop'])}",
             f"TP1：{_fmt(sig['tp1'])}"]
    if sig.get("tp2"):
        lines.append(f"TP2：{_fmt(sig['tp2'])}")
    if sig.get("tp3"):
        lines.append(f"TP3：{_fmt(sig['tp3'])}")
    lines.append("為什麼：")
    lines += [f"・{r}" for r in sig["reasons"]]
    lines.append(f"資料來源：{sig['source']}")
    if public_url:
        lines.append(f"詳情：{public_url.rstrip('/')}/#signal-{sig['id']}")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


class TelegramNotifier:
    def __init__(self, settings: Settings, store: Store):
        self.s = settings
        self.store = store

    @property
    def active(self) -> bool:
        return bool(self.s.alerts_enabled and self.s.telegram_bot_token and self.s.telegram_chat_id)

    def verdict(self, strategy: str) -> str:
        rep = self.store.backtest_report()
        if not rep:
            return "尚未驗證"
        tf = "4h"
        for s in rep.get("summary", []):
            if s["strategy"] == strategy and s["tf"] == tf:
                return s["verdict"]
        return "尚未驗證"

    def __call__(self, sig: dict, ctx: dict) -> None:
        if not self.active or sig.get("notified"):
            return
        v = self.verdict(sig["strategy"])
        if v != "通過" and not self.s.alert_unvalidated:
            self.store.mark_notified(sig["id"], -2)  # 策略未通過驗證，不推播
            return
        text = format_alert(sig, ctx["market"].name, self.s.public_url)
        text = text.replace(DISCLAIMER, f"策略驗證：{v}\n{DISCLAIMER}")
        asyncio.get_event_loop().create_task(self._send(sig["id"], text))

    def flow(self, ev: dict, market) -> None:
        if not self.active or not self.s.alert_flows:
            return
        t = datetime.fromtimestamp(ev["ts"], TAIPEI).strftime("%Y-%m-%d %H:%M")
        lines = [f"💰 資金異動｜{market.name}｜{ev['label']}", f"時間：{t}（台灣時間）",
                 f"現價：{_fmt(ev.get('price'))}", "為什麼留意："]
        lines += [f"・{r}" for r in ev["reasons"]]
        if self.s.public_url:
            lines.append(f"網頁：{self.s.public_url}")
        lines.append(DISCLAIMER)
        asyncio.get_event_loop().create_task(self._send(ev["id"], "\n".join(lines), flow=True))

    async def _send(self, signal_id: int, text: str, flow: bool = False) -> None:
        url = f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(url, json={"chat_id": self.s.telegram_chat_id, "text": text,
                                            "disable_web_page_preview": True})
            ok = r.status_code == 200 and r.json().get("ok") is True
        except httpx.HTTPError:
            ok = False
        if flow:
            self.store.mark_flow_notified(signal_id, 1 if ok else -1)
        else:
            self.store.mark_notified(signal_id, 1 if ok else -1)
        if not ok:
            log.warning("telegram send failed for signal %s", signal_id)
