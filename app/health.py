"""資料新鮮度健康檢查（R011／I-032，延伸 I-006、I-019）。

每個資料來源與排程設「最長允許延遲」：超過標「延遲」（warn），嚴重超過或拿不到標「異常」（error）。
整體狀態：有 error → 異常；只有 warn → 延遲；全部正常 → 正常。只做顯示，不影響訊號規則
（K 線過期時暫停新訊號是原本就有的規則，I-006）。"""
from __future__ import annotations

from typing import Any

from app.config import Settings
from app.markets import MARKETS
from app.store import Store

FLOW_MAX_AGE = 3 * 3600        # 持倉量快照（1h 一筆）超過 3 小時沒更新
LIQ_MAX_AGE = 3 * 3600         # 爆倉密集帶每小時重算
BACKTEST_MAX_AGE = 7 * 86400   # 回測只在按鈕時跑：超過 7 天只提醒


def _age(sec: float) -> str:
    if sec < 3600:
        return f"{int(sec // 60)} 分鐘"
    if sec < 86400:
        return f"{sec / 3600:.1f} 小時"
    return f"{sec / 86400:.1f} 天"


def checks(store: Store, settings: Settings, now: int, tf_sec: int) -> dict[str, Any]:
    out: list[dict] = []

    def add(cid: str, label: str, status: str, msg: str) -> None:
        out.append({"id": cid, "label": label, "status": status, "msg": msg})

    last = int(store.get_meta("last_scan") or 0)
    lim = settings.scan_interval_sec * 3
    if not last:
        add("scan", "掃描循環", "error", "還沒有完成過掃描")
    else:
        age = now - last
        add("scan", "掃描循環", "ok" if age <= lim else "error",
            f"{_age(age)}前" + ("" if age <= lim else f"（應每 {settings.scan_interval_sec // 60} 分鐘一次）"))

    status = store.market_status()
    for m in MARKETS:
        if m.kind == "radar":
            continue
        st = status.get(m.key) or {}
        name = m.name
        state = st.get("state")
        lbc = st.get("last_bar_close")
        if state in (None, "NO_DATA"):
            add(f"k:{m.key}", f"{name} K 線", "error", "拿不到行情資料")
        elif state == "STALE" or (lbc and now - lbc > 2 * tf_sec):
            add(f"k:{m.key}", f"{name} K 線", "error",
                f"最後收盤 {_age(now - lbc)}前，已暫停新訊號" if lbc else "資料過期，已暫停新訊號")
        else:
            add(f"k:{m.key}", f"{name} K 線", "ok", f"來源 {st.get('source')}・最後收盤 {_age(now - lbc)}前" if lbc else "正常")
        if "binance" not in m.symbols or settings.demo_mode or m.kind == "chart":
            continue   # 只看圖表的黃金、原油不抓資金數據（2026-12-13）
        fl = st.get("flow") or {}
        oi_ts = fl.get("oi_ts")
        if not fl.get("available"):
            add(f"f:{m.key}", f"{name} 資金數據", "warn", fl.get("note") or "暫時拿不到")
        elif oi_ts and now - oi_ts > FLOW_MAX_AGE:
            add(f"f:{m.key}", f"{name} 資金數據", "warn", f"持倉量最後更新 {_age(now - oi_ts)}前")
        else:
            miss = [n for k, n in (("funding_3d", "資金費率"), ("retail_ls", "多空比"), ("oi_3h", "持倉量")) if fl.get(k) is None]
            add(f"f:{m.key}", f"{name} 資金數據", "warn" if miss else "ok",
                ("缺 " + "、".join(miss)) if miss else "正常")
        liq = st.get("liq")
        if liq and now - liq.get("at", 0) > LIQ_MAX_AGE:
            add(f"l:{m.key}", f"{name} 爆倉密集帶", "warn", f"{_age(now - liq.get('at', 0))}前算的")

    if settings.radar_enabled and ("binance" in settings.sources or settings.demo_mode):
        ra = int(store.get_meta("radar_at") or 0)
        rl = settings.radar_interval_sec * 3
        if not ra:
            add("radar", "小幣雷達", "warn", "還沒有跑過")
        else:
            add("radar", "小幣雷達", "ok" if now - ra <= rl else "warn", f"{_age(now - ra)}前")

    rep = store.backtest_report()
    fin = (rep or {}).get("finished_at")
    if not fin:
        add("backtest", "回測", "warn", "還沒有回測結果，請按「執行回測」")
    else:
        add("backtest", "回測", "ok" if now - fin <= BACKTEST_MAX_AGE else "warn",
            f"上次完成 {_age(now - fin)}前" + ("" if now - fin <= BACKTEST_MAX_AGE else "，建議重跑"))

    worst = "error" if any(c["status"] == "error" for c in out) else \
        "warn" if any(c["status"] == "warn" for c in out) else "ok"
    return {"status": worst, "label": {"ok": "正常", "warn": "延遲", "error": "異常"}[worst],
            "checks": out, "checked_at": now}
