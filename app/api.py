"""網頁與 JSON API。"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.alerts import DISCLAIMER, TelegramNotifier
from app.config import Settings, load_settings
from app.backtest import run_backtest
from app.engine import Engine
from app.flows import fetch_flow
from app import radar
from app.markets import MARKET_BY_KEY, MARKETS, set_watchlist
from app.metrics import summarise
from app.sources.binance import BinanceSource
from app.sources.bybit import BybitSource
from app.sources.demo import DemoSource
from app.sources.okx import OkxSource
from app.store import Store
from app.strategies import STRATEGIES, STRATEGY_NAMES

log = logging.getLogger("api")
STATIC = os.path.join(os.path.dirname(__file__), "static")


def build_sources(settings: Settings, client: httpx.AsyncClient) -> dict:
    if settings.demo_mode:
        return {"demo": DemoSource()}
    all_sources = {"binance": BinanceSource(client), "okx": OkxSource(client),
                   "bybit": BybitSource(client)}
    return {k: v for k, v in all_sources.items() if k in settings.sources}


def create_app(settings: Settings | None = None, start_scheduler: bool = True) -> FastAPI:
    settings = settings or load_settings()
    set_watchlist(list(settings.watchlist), settings.max_watchlist)
    store = Store(settings.db_path)
    state: dict = {}

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        client = httpx.AsyncClient(timeout=settings.http_timeout_sec,
                                   headers={"User-Agent": "crypto-ai-trading-intel/" + __version__})
        notifier = TelegramNotifier(settings, store)
        sources = build_sources(settings, client)
        flow_fetcher = None
        if not settings.demo_mode and "binance" in settings.sources:
            async def flow_fetcher(symbol: str):  # noqa: E306
                return await fetch_flow(client, symbol)
        engine = Engine(settings, store, sources, notifier=notifier,
                        flow_fetcher=flow_fetcher, flow_notifier=notifier.flow)
        state["engine"] = engine
        engine.restore_radar_markets()

        async def radar_fn():
            if settings.demo_mode:
                return radar.demo_scan(settings)
            fixed = [m for m in MARKETS if m.kind != "radar"]
            exclude = {m.key for m in fixed} | {m.symbols.get("binance", "")[:-4] for m in fixed}
            src = sources.get("binance")

            async def klines(symbol: str):
                return await src.fetch_klines(symbol, "4h", 800)
            return await radar.scan(client, settings, exclude, klines_fn=klines if src else None)
        task = None
        bt: dict = {"task": None}

        async def backtest_job() -> None:
            try:
                log.info("backtest start")
                await run_backtest(settings, store, sources, log=log.info)
                log.info("backtest done")
            except Exception:  # noqa: BLE001
                log.exception("backtest failed")
        if start_scheduler:
            async def loop() -> None:
                while True:
                    try:
                        await engine.scan_all()
                    except Exception:  # noqa: BLE001
                        log.exception("scan failed")
                    last_radar = int(store.get_meta("radar_at") or 0)
                    radar_ok = settings.radar_enabled and ("binance" in settings.sources or settings.demo_mode)
                    if radar_ok and time.time() - last_radar >= settings.radar_interval_sec:
                        try:
                            await engine.scan_radar(radar_fn)
                        except Exception:  # noqa: BLE001
                            log.exception("radar failed")
                        store.set_meta("radar_at", str(int(time.time())))
                    rep = store.backtest_report()
                    due = rep is None or time.time() - rep["generated_at"] > settings.backtest_interval_sec
                    if settings.backtest_enabled and due and (bt["task"] is None or bt["task"].done()):
                        # 回測在背景跑（計算在執行緒內），不擋住每 5 分鐘的即時掃描
                        bt["task"] = asyncio.create_task(backtest_job())
                    await asyncio.sleep(settings.scan_interval_sec)
            task = asyncio.create_task(loop())
        yield
        if task:
            task.cancel()
        if bt["task"]:
            bt["task"].cancel()
        await client.aclose()

    app = FastAPI(title="Crypto AI Trading Intelligence", version=__version__, lifespan=lifespan)
    app.state.store = store
    app.state.settings = settings

    @app.get("/api/health")
    def health() -> dict:
        last = store.get_meta("last_scan")
        now = int(time.time())
        ok = last is not None and now - int(last) < settings.scan_interval_sec * 3
        return {"ok": ok, "version": __version__, "last_scan": int(last) if last else None,
                "demo": settings.demo_mode}

    @app.get("/api/overview")
    def overview() -> dict:
        status = store.market_status()
        return {
            "version": __version__,
            "demo": settings.demo_mode,
            "timeframe": settings.timeframe,
            "live_since": int(store.get_meta("live_since") or 0) or None,
            "last_scan": int(store.get_meta("last_scan") or 0) or None,
            "sources": list(settings.sources),
            "costs": settings.costs.snapshot(),
            "alerts": bool(settings.alerts_enabled and settings.telegram_bot_token),
            "channels": _channels(settings),
            "account": {"usdt": settings.account_usdt, "risk_pct": settings.risk_pct},
            "disclaimer": DISCLAIMER,
            "strategies": STRATEGY_NAMES,
            "live_strategies": list(STRATEGIES),
            "validation": _validation(store),
            "markets": [{"key": m.key, "name": m.name, "group": m.group, "note": m.note, "kind": m.kind,
                         "status": status.get(m.key)} for m in MARKETS],
        }

    @app.get("/api/summary")
    def summary(market: str | None = None, mode: str = Query("live", pattern="^(live|backtest)$"),
                strategy: str | None = None) -> dict:
        if market and market not in MARKET_BY_KEY:
            raise HTTPException(404, "unknown market")
        sigs = store.signals(market=market, strategy=strategy, mode=mode)
        late = store.signals(market=market, strategy=strategy, mode="late") if mode == "live" else []
        per_strategy = {k: summarise([s for s in sigs if s["strategy"] == k]) for k in STRATEGIES}
        for v in per_strategy.values():
            v.pop("equity"), v.pop("monthly")
        recent = sorted(sigs + late, key=lambda s: (s["bar_ts"], s["id"]), reverse=True)[:30]
        return {"mode": mode, "market": market, "summary": summarise(sigs),
                "by_strategy": per_strategy, "late_count": len(late),
                "recent": [_brief(s) for s in recent]}

    @app.get("/api/flows")
    def flows(market: str | None = None) -> dict:
        if market == "RADAR":
            rows = [f for f in store.flows(limit=200) if f["market"].startswith(radar.PREFIX)][:40]
        else:
            rows = store.flows(market=market, limit=40)
        return {"flows": rows}

    @app.get("/api/open")
    def open_positions() -> dict:
        """模擬持倉：上線後發布、尚未出場的訊號，用最新價算浮動 R（未扣成本）。"""
        st = store.market_status()
        out = []
        for sg in store.signals(status="OPEN"):
            if sg["mode"] not in ("live", "late"):
                continue
            price = ((st.get(sg["market"]) or {}).get("ticker") or {}).get("price")
            risk = abs(sg["entry"] - sg["stop"])
            sgn = 1 if sg["direction"] == "LONG" else -1
            fr = sgn * (price - sg["entry"]) / risk if price and risk else None
            if fr is not None and sg["tp1_hit"] and sg["exit_plan"] != "full_at_tp1":
                tp1_r = sgn * (sg["tp1"] - sg["entry"]) / risk
                fr = 0.5 * tp1_r + 0.5 * fr  # 已在 TP1 出一半
            m = MARKET_BY_KEY.get(sg["market"])
            out.append({**_brief(sg), "market_name": m.name if m else sg["market"],
                        "strategy_name": STRATEGY_NAMES.get(sg["strategy"], sg["strategy"]),
                        "price": price, "float_r": round(fr, 2) if fr is not None else None,
                        "tp2": sg["tp2"], "tp3": sg["tp3"], "detected_at": sg["detected_at"]})
        out.sort(key=lambda x: x["detected_at"], reverse=True)
        return {"positions": out}

    @app.get("/api/feed")
    def feed(limit: int = Query(60, ge=1, le=200)) -> dict:
        """通知中心：即時／遲到訊號＋資金異動，新的在前。"""
        val = _validation(store)
        items = []
        for sg in store.signals(mode="live") + store.signals(mode="late"):
            m = MARKET_BY_KEY.get(sg["market"])
            v = val.get(sg["strategy"], "尚未驗證")
            low = v != "通過" or (m is not None and m.kind == "radar")
            items.append({"type": "signal", "id": sg["id"], "ts": sg["detected_at"], "market": sg["market"],
                          "market_name": m.name if m else sg["market"], "direction": sg["direction"],
                          "title": STRATEGY_NAMES.get(sg["strategy"], sg["strategy"]),
                          "verdict": v, "low_confidence": low, "late": sg["mode"] == "late",
                          "poor_location": (sg.get("params") or {}).get("location_ok") is False,
                          "grade": (sg.get("params") or {}).get("grade"),
                          "tp2": sg["tp2"], "tp3": sg["tp3"],
                          "location": (sg.get("params") or {}).get("location"),
                          "entry": sg["entry"], "stop": sg["stop"], "tp1": sg["tp1"],
                          "status": sg["status"], "net_r": sg["net_r"]})
        for f in store.flows(limit=limit):
            items.append({"type": "flow", "id": f["id"], "ts": f["ts"], "market": f["market"],
                          "market_name": (f["market"][len(radar.PREFIX):] + "（雷達）") if f["market"].startswith(radar.PREFIX)
                          else (MARKET_BY_KEY[f["market"]].name if f["market"] in MARKET_BY_KEY else f["market"]),
                          "direction": f["direction"], "title": f["label"], "chased": f["chased"],
                          "detail": f["reasons"][0] if f["reasons"] else ""})
        items.sort(key=lambda x: x["ts"], reverse=True)
        return {"items": items[:limit], "channels": _channels(settings)}

    @app.get("/api/radar")
    def radar_view() -> dict:
        raw = store.get_meta("radar")
        return {"radar": json.loads(raw) if raw else None, "enabled": settings.radar_enabled,
                "watchlist": [m.key for m in MARKETS if m.kind == "watch"],
                "tracked": [{"key": m.key, "status": store.market_status().get(m.key)} for m in MARKETS if m.kind == "radar"]}

    @app.get("/api/backtest")
    def backtest() -> dict:
        return {"report": store.backtest_report()}

    @app.get("/api/signals/{signal_id}")
    def signal(signal_id: int) -> dict:
        s = store.signal(signal_id)
        if not s:
            raise HTTPException(404, "not found")
        bars = store.load_candles(s["source"], s["market"], s["tf"], 5000)
        idx = next((i for i, c in enumerate(bars) if c.ts == s["bar_ts"]), None)
        window = []
        if idx is not None:
            end = idx + 1 + max(s["bars_held"], 0) + 5
            window = [c.__dict__ for c in bars[max(0, idx - 40): end]]
        return {**s, "strategy_name": STRATEGY_NAMES.get(s["strategy"], s["strategy"]),
                "market_name": MARKET_BY_KEY[s["market"]].name, "candles": window}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(os.path.join(STATIC, "index.html"))

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _channels(settings: Settings) -> dict:
    tg_ready = bool(settings.telegram_bot_token and settings.telegram_chat_id)
    if settings.alerts_enabled and tg_ready:
        tg = "開"
    elif settings.alerts_enabled:
        tg = "關（.env 缺 token 或 chat id）"
    else:
        tg = "關（ALERTS_ENABLED=0）"
    return {"web": "開", "telegram": tg, "telegram_on": settings.alerts_enabled and tg_ready,
            "radar_signals": settings.radar_signals}


def _validation(store: Store) -> dict:
    rep = store.backtest_report()
    if not rep:
        return {}
    return {s["strategy"]: s["verdict"] for s in rep.get("summary", []) if s["tf"] == "4h"}


def _brief(s: dict) -> dict:
    keys = ("id", "market", "strategy", "direction", "mode", "bar_close_ts", "entry", "stop",
            "tp1", "status", "tp1_hit", "best_tp", "exit_reason", "net_r", "ambiguous", "source")
    out = {k: s[k] for k in keys}
    out["poor_location"] = (s.get("params") or {}).get("location_ok") is False
    out["grade"] = (s.get("params") or {}).get("grade")
    return out
