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

    def __call__(self, sig: dict, ctx: dict) -> None:
        if not self.active or sig.get("notified"):
            return
        text = format_alert(sig, ctx["market"].name, self.s.public_url)
        asyncio.get_event_loop().create_task(self._send(sig["id"], text))

    async def _send(self, signal_id: int, text: str) -> None:
        url = f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(url, json={"chat_id": self.s.telegram_chat_id, "text": text,
                                            "disable_web_page_preview": True})
            ok = r.status_code == 200 and r.json().get("ok") is True
        except httpx.HTTPError:
            ok = False
        self.store.mark_notified(signal_id, 1 if ok else -1)
        if not ok:
            log.warning("telegram send failed for signal %s", signal_id)
