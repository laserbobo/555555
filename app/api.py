"""網頁與 JSON API。"""
from __future__ import annotations

import asyncio
import contextlib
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
from app.engine import Engine
from app.markets import MARKET_BY_KEY, MARKETS
from app.metrics import summarise
from app.sources.binance import BinanceSource
from app.sources.bybit import BybitSource
from app.sources.demo import DemoSource
from app.sources.okx import OkxSource
from app.store import Store
from app.strategies import STRATEGY_NAMES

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
    store = Store(settings.db_path)
    state: dict = {}

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        client = httpx.AsyncClient(timeout=settings.http_timeout_sec,
                                   headers={"User-Agent": "crypto-ai-trading-intel/" + __version__})
        notifier = TelegramNotifier(settings, store)
        engine = Engine(settings, store, build_sources(settings, client), notifier=notifier)
        state["engine"] = engine
        task = None
        if start_scheduler:
            async def loop() -> None:
                while True:
                    try:
                        await engine.scan_all()
                    except Exception:  # noqa: BLE001
                        log.exception("scan failed")
                    await asyncio.sleep(settings.scan_interval_sec)
            task = asyncio.create_task(loop())
        yield
        if task:
            task.cancel()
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
            "disclaimer": DISCLAIMER,
            "strategies": STRATEGY_NAMES,
            "markets": [{"key": m.key, "name": m.name, "group": m.group, "note": m.note,
                         "status": status.get(m.key)} for m in MARKETS],
        }

    @app.get("/api/summary")
    def summary(market: str | None = None, mode: str = Query("live", pattern="^(live|backtest)$"),
                strategy: str | None = None) -> dict:
        if market and market not in MARKET_BY_KEY:
            raise HTTPException(404, "unknown market")
        sigs = store.signals(market=market, strategy=strategy, mode=mode)
        late = store.signals(market=market, strategy=strategy, mode="late") if mode == "live" else []
        per_strategy = {k: summarise([s for s in sigs if s["strategy"] == k]) for k in STRATEGY_NAMES}
        for v in per_strategy.values():
            v.pop("equity"), v.pop("monthly")
        recent = sorted(sigs + late, key=lambda s: (s["bar_ts"], s["id"]), reverse=True)[:30]
        return {"mode": mode, "market": market, "summary": summarise(sigs),
                "by_strategy": per_strategy, "late_count": len(late),
                "recent": [_brief(s) for s in recent]}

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


def _brief(s: dict) -> dict:
    keys = ("id", "market", "strategy", "direction", "mode", "bar_close_ts", "entry", "stop",
            "tp1", "status", "tp1_hit", "best_tp", "exit_reason", "net_r", "ambiguous", "source")
    return {k: s[k] for k in keys}
