"""網頁與 JSON API。"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import resource
import sys
import time

import httpx
from fastapi import Body, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.alerts import DISCLAIMER, TelegramNotifier, market_ticks
from app.config import Settings, load_settings
from app.state import LIVE_GATES
from app.backtest import user_verdict, wf_detail, CODE_VERSION, report_ok, MIN_OOS, MIN_OOS_POOLED, WF_MIN_TOTAL, diagnose, record_aborted, verdict_detail
from app.engine import Engine
from app.flows import fetch_flow, fetch_liq
from app.resonance import fetch_mtf
from app.cvd import fetch_cvd
from app import radar
from app.markets import MARKET_BY_KEY, MARKETS, NO_SIGNAL, RETIRED_BY_KEY, SHOW_ALTS, SHOW_RADAR_TAB, SIGNAL_OFF, off_page, set_watchlist
from app.metrics import as_ret, float_pnl, summarise, tp1_realized
from app.sources.binance import BinanceSource
from app.sources.bybit import BybitSource
from app.sources.demo import DemoSource
from app.sources.okx import OkxSource
from app.store import Store
from app.strategies import ACTIVE_NAMES, CORE_OFF_STRATEGIES, EXPERIMENTAL, LIVE_1H, PAPER_STRATEGIES, RETIRED, STRATEGIES, STRATEGY_NAMES, STOPPED_STRATEGIES, hidden_record

log = logging.getLogger("api")
# 回測區塊不顯示的策略：已淘汰，或主幣停用（網頁回測只跑主幣；雷達小幣仍在用的 Vegas＋量能也不列，v0.4.168）
BT_OFF_PAGE = RETIRED | CORE_OFF_STRATEGIES
STATIC = os.path.join(os.path.dirname(__file__), "static")


def build_sources(settings: Settings, client: httpx.AsyncClient) -> dict:
    if settings.demo_mode:
        return {"demo": DemoSource()}
    all_sources = {"binance": BinanceSource(client), "okx": OkxSource(client),
                   "bybit": BybitSource(client)}
    return {k: v for k, v in all_sources.items() if k in settings.sources}


def _deploy_info(settings: Settings) -> dict:
    """目前部署的版本、上次自動更新、最近一次退回（由 scripts/autoupdate.sh 寫入）。"""
    info: dict = {"commit": (os.environ.get("GIT_COMMIT") or "")[:7] or None,
                  "built_at": int(os.environ.get("BUILD_TIME") or 0) or None}
    try:
        with open(os.path.join(settings.data_dir, "deploy-status.json"), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return info
    info.update({"auto": True, "branch": st.get("branch"), "updated_at": st.get("updated_at"),
                 "last_rollback": st.get("last_rollback"), "events": st.get("events", [])[:5]})
    info["commit"] = info["commit"] or st.get("commit")
    return info


def create_app(settings: Settings | None = None, start_scheduler: bool = True) -> FastAPI:
    settings = settings or load_settings()
    set_watchlist(list(settings.watchlist), settings.max_watchlist)
    store = Store(settings.db_path)
    store.hidden_strategies = set(RETIRED | EXPERIMENTAL)  # 淘汰／實驗策略的舊即時訊號不出現在列表、績效、通知
    store.hidden_record = hidden_record  # 停用策略已結束的舊紀錄：主幣 Vegas＋量能、超級趨勢、F，雷達 MACD
    state: dict = {}
    bt: dict = {"task": None, "proc": None, "status": "idle", "progress": "", "error": None,
                "started_at": None, "cancel": False}

    def _running() -> bool:
        return bt["task"] is not None and not bt["task"].done()

    def _limit_child() -> None:  # 在子行程內執行：降低優先權、限制記憶體
        try:
            os.nice(settings.backtest_nice)
        except OSError:
            pass
        if settings.backtest_mem_mb > 0:
            lim = settings.backtest_mem_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (lim, lim))

    async def backtest_job(trigger: str, markets: list[str] | None = None) -> None:
        """回測在獨立子行程跑（低優先權、記憶體上限），可隨時中止；網頁與即時訊號不受影響。
        中途中止或失敗：結果整份丟棄，上一次完成的結果照常顯示。"""
        started = int(time.time())
        run_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime(started))
        bt.update(status="running", progress="準備中", error=None, started_at=started, cancel=False)
        env = {**os.environ, "DATA_DIR": settings.data_dir, "DEMO_MODE": "1" if settings.demo_mode else "0",
               "DATA_SOURCES": ",".join(settings.sources), "WATCHLIST": ",".join(settings.watchlist),
               "MALLOC_ARENA_MAX": "2", "PYTHONUNBUFFERED": "1"}
        if markets:
            env["BACKTEST_MARKETS"] = ",".join(markets)   # 使用者 2026-12-13：網頁勾選這次要回測的幣
        log.info("backtest start (%s)", trigger)
        done = False
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "app.backtest", "--worker", "--trigger", trigger,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                preexec_fn=_limit_child, env=env)
            bt["proc"] = proc
            assert proc.stdout
            async for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "progress" in msg:
                    bt["progress"] = msg["progress"]
                if "done" in msg:
                    done = True
            err = (await proc.stderr.read()).decode(errors="replace") if proc.stderr else ""
            code = await proc.wait()
            if bt["cancel"]:
                bt.update(status="cancelled", progress="")
                await asyncio.to_thread(record_aborted, store, run_id, started, trigger, "已中止")
                log.info("backtest cancelled")
            elif done and code == 0:
                bt.update(status="done", progress="")
                log.info("backtest done")
            else:
                tail = err.strip().splitlines()[-1:] or [f"結束碼 {code}"]
                if "MemoryError" in err:
                    tail = [f"記憶體超過上限 {settings.backtest_mem_mb} MB"]
                bt.update(status="error", error=tail[0][:200], progress="")
                await asyncio.to_thread(record_aborted, store, run_id, started, trigger, "失敗")
                log.error("backtest failed: %s", err[-2000:])
        except Exception as e:  # noqa: BLE001
            log.exception("backtest failed")
            bt.update(status="error", error=str(e)[:200], progress="")
        finally:
            bt["proc"] = None

    async def _stop_proc() -> None:
        proc = bt.get("proc")
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        _one_time_cleanup(store)
        client = httpx.AsyncClient(timeout=settings.http_timeout_sec,
                                   headers={"User-Agent": "crypto-ai-trading-intel/" + __version__})
        notifier = TelegramNotifier(settings, store)
        sources = build_sources(settings, client)
        flow_fetcher = liq_fetcher = mtf_fetcher = cvd_fetcher = None
        if not settings.demo_mode and "binance" in settings.sources:
            async def mtf_fetcher(symbol: str, direction: str, anchor: int):  # noqa: E306
                return await fetch_mtf(client, symbol, direction, anchor)

            async def cvd_fetcher(symbol: str, direction: str, anchor: int):  # noqa: E306
                return await fetch_cvd(client, symbol, direction, anchor)

            async def flow_fetcher(symbol: str):  # noqa: E306
                return await fetch_flow(client, symbol)

            async def liq_fetcher(symbol: str):  # noqa: E306
                return await fetch_liq(client, symbol)
        from app import trader as trader_mod
        trader = trader_mod.build(settings, store, client, notify=notifier.trade)
        state["trader"] = trader
        engine = Engine(settings, store, sources, notifier=notifier,
                        flow_fetcher=flow_fetcher, flow_notifier=notifier.flow, liq_fetcher=liq_fetcher,
                        mtf_fetcher=mtf_fetcher, cvd_fetcher=cvd_fetcher,
                        executor=None if settings.demo_mode else trader,
                        radar_gate=None if settings.demo_mode else trader.radar_gate)
        state["engine"] = engine
        engine.restore_radar_markets()

        async def radar_fn():
            if settings.demo_mode:
                return radar.demo_scan(settings)
            fixed = [m for m in MARKETS if m.kind != "radar"]
            exclude = {m.key for m in fixed} | {m.symbols.get("binance", "")[:-4] for m in fixed} | NO_SIGNAL
            src = sources.get("binance")

            async def klines(symbol: str):
                return await src.fetch_klines(symbol, "4h", 1500)  # EMA676 需要足夠歷史才可靠
            snap = await radar.scan(client, settings, exclude, klines_fn=klines if src else None)
            tk = radar.ticks()
            if tk:  # 使用者 2026-12-15：價格照幣安最小跳動單位顯示（SOL 只能下到小數 2 位）
                store.set_meta("ticks", json.dumps(tk))
            return snap
        task = None
        state["sources"] = sources
        if start_scheduler:
            async def loop() -> None:
                while True:
                    try:
                        await engine.scan_all()
                    except Exception:  # noqa: BLE001
                        log.exception("scan failed")
                    try:
                        await trader.reconcile()
                    except Exception:  # noqa: BLE001
                        log.exception("trade reconcile failed")
                    last_radar = int(store.get_meta("radar_at") or 0)
                    radar_ok = settings.radar_enabled and ("binance" in settings.sources or settings.demo_mode)
                    if radar_ok and time.time() - last_radar >= settings.radar_interval_sec:
                        try:
                            await engine.scan_radar(radar_fn)
                        except Exception:  # noqa: BLE001
                            log.exception("radar failed")
                        store.set_meta("radar_at", str(int(time.time())))
                    # 回測永遠只在使用者按「執行回測」時才跑（舊的 BACKTEST_ENABLED 設定已失效）
                    # 使用者 2026-12-21：4H 收盤後 10 秒就先掃一輪（訊號、TG、實單不用等下一輪），平時照舊每 5 分鐘
                    await asyncio.sleep(next_scan_wait(time.time(), engine.tf_sec, settings.scan_interval_sec))
            task = asyncio.create_task(loop())

            async def exit_watch() -> None:
                # v0.4.126：每 10 秒看現價，碰到止盈／止損價位就立刻重掃該市場（不等 5 分鐘一輪）
                while True:
                    await asyncio.sleep(10)
                    try:
                        px = await _binance_all()
                        if px:
                            await engine.watch_exits(px)
                    except Exception:  # noqa: BLE001
                        log.exception("exit watch failed")
            watch_task = asyncio.create_task(exit_watch())

            async def trade_watch() -> None:
                # v0.4.141：實單對帳不再等整輪掃描跑完（TP1 成交後保本止損會晚好幾分鐘才掛）。
                # 每 2 秒看一次部位數量，一變動就立刻對帳；每 10 秒再完整對帳一次當備援
                n = 0
                while True:
                    await asyncio.sleep(2)
                    n += 1
                    try:
                        if n % 5 == 0:
                            await trader.reconcile()
                        else:
                            await trader.watch_positions()
                    except Exception as e:  # noqa: BLE001
                        log.warning("trade watch: %s", e)
                        if getattr(e, "status", None) in (418, 429):   # 幣安限流 → 先停一下
                            await asyncio.sleep(30)
            trade_task = asyncio.create_task(trade_watch())

            async def close_watch() -> None:
                # v0.4.142：4H 收盤後 10 秒，有實單的幣先掃，判定規則出場就馬上平倉，不排在整輪掃描裡
                while True:
                    await asyncio.sleep(next_scan_wait(time.time(), engine.tf_sec, engine.tf_sec))
                    try:
                        close_ts = int(time.time()) // engine.tf_sec * engine.tf_sec
                        await engine.scan_held(trader.open_markets(), close_ts, trader.reconcile)
                    except Exception:  # noqa: BLE001
                        log.exception("close watch failed")
            close_task = asyncio.create_task(close_watch())
        yield
        if task:
            task.cancel()
            watch_task.cancel()
            trade_task.cancel()
            close_task.cancel()
        if _running():
            bt["cancel"] = True
            await _stop_proc()
        if bt["task"]:
            bt["task"].cancel()
        await client.aclose()

    app = FastAPI(title="Crypto AI Trading Intelligence", version=__version__, lifespan=lifespan)
    store.meta_default("paper_since", str(int(time.time())))  # 新模擬單規則的起點，之前的即時訊號封存
    app.state.store = store
    app.state.settings = settings

    def _trade_auth(token: str | None) -> None:
        if not settings.trade_admin_token:
            raise HTTPException(403, "沒有設定 TRADE_ADMIN_TOKEN，只能在主機用指令開關")
        if not token or not hmac.compare_digest(token, settings.trade_admin_token):
            raise HTTPException(403, "管理密碼錯誤")

    @app.get("/api/trade")
    async def trade_status() -> dict:
        """自動下單狀態與最近紀錄（不含任何金鑰）。只列目前環境的單；持倉中的附即時浮動損益。"""
        t = state.get("trader")
        if t is None:
            return {"summary": None, "rows": []}
        keep = ("id", "signal_id", "market", "symbol", "direction", "env", "status", "reason", "qty", "entry",
                "stop", "tp1", "tp3", "be_moved", "created_at", "opened_at", "closed_at", "exit_reason", "pnl_u", "fee_u")
        fl = await t.floats(await _binance_all())
        return {"summary": t.summary(), "totals": t.totals(), "rows": [{**{k: r[k] for k in keep}, **fl.get(r["id"], {}), **t.skipped_result(r)}
                                               for r in t.page_rows(30)]}

    @app.post("/api/trade/switch")
    def trade_switch(on: bool, x_admin_token: str | None = Header(default=None)) -> dict:
        _trade_auth(x_admin_token)
        t = state.get("trader")
        if t is None:
            raise HTTPException(503, "下單模組還沒啟動")
        t.set_switch(on)
        return t.summary()

    @app.post("/api/trade/close-all")
    async def trade_close_all(x_admin_token: str | None = Header(default=None)) -> dict:
        _trade_auth(x_admin_token)
        t = state.get("trader")
        if t is None:
            raise HTTPException(503, "下單模組還沒啟動")
        t.set_switch(False)
        return {"closed": await t.close_all(), "summary": t.summary()}

    @app.get("/api/health")
    def health() -> dict:
        last = store.get_meta("last_scan")
        now = int(time.time())
        ok = last is not None and now - int(last) < settings.scan_interval_sec * 3
        from app.health import checks
        from app.engine import TF_SECONDS
        return {"ok": ok, "version": __version__, "last_scan": int(last) if last else None,
                "demo": settings.demo_mode,
                "data": checks(store, settings, now, TF_SECONDS[settings.timeframe])}

    @app.get("/api/overview")
    def overview() -> dict:
        status = store.market_status()
        return {
            "version": __version__,
            "deploy": _deploy_info(settings),
            "demo": settings.demo_mode,
            "timeframe": settings.timeframe,
            "live_since": int(store.get_meta("live_since") or 0) or None,
            "last_scan": int(store.get_meta("last_scan") or 0) or None,
            "health": _health(store, settings),
            "sources": list(settings.sources),
            "costs": settings.costs.snapshot(),
            "alerts": bool(settings.alerts_enabled and settings.telegram_bot_token),
            "channels": _channels(settings),
            "account": {"position_u": settings.position_u},
            "paper_rule": {"grades": [] if settings.paper_any_grade else list(settings.paper_grades), "any_grade": settings.paper_any_grade, "require_validated": settings.paper_require_validated,
                           "radar": settings.paper_radar and SHOW_ALTS, "trial": list(settings.paper_trial)},
            "paper_since": int(store.get_meta("paper_since") or 0),
            "disclaimer": DISCLAIMER,
            "strategies": ACTIVE_NAMES,
            "retired": sorted(RETIRED),
            "experimental": sorted(EXPERIMENTAL),
            "gates_live": LIVE_GATES,
            "live_strategies": [k for k in [*STRATEGIES, *LIVE_1H] if k not in STOPPED_STRATEGIES],
            "paper_strategies": sorted(PAPER_STRATEGIES - STOPPED_STRATEGIES),
            "validation": _validation(store),
            "core_off": sorted(CORE_OFF_STRATEGIES),   # 主幣停用：網頁不拿主幣回測的結論標示它
            "ticks": market_ticks(store),
            "show_alts": SHOW_ALTS,
            "show_radar_tab": SHOW_RADAR_TAB,
            "markets": [{"key": m.key, "name": m.name, "group": m.group, "note": m.note, "kind": m.kind,
                         "signal_off": m.key in SIGNAL_OFF, "status": status.get(m.key)} for m in MARKETS
                        if SHOW_ALTS or m.kind != "radar"],
        }

    @app.get("/api/summary")
    def summary(market: str | None = None, mode: str = Query("live", pattern="^(live|backtest)$"),
                strategy: str | None = None) -> dict:
        """績效只來自兩個地方：
        live＝上線後、符合模擬單規則的即時訊號（paper_since 之後）；backtest＝最近一次「完成」的回測執行。"""
        if market and market not in MARKET_BY_KEY:
            raise HTTPException(404, "unknown market")
        if mode == "backtest":
            rep = store.backtest_report()
            if not report_ok(rep) or "trades" not in rep:
                return {"mode": mode, "market": market, "available": False, "summary": summarise([]),
                        "by_strategy": {}, "recent": [], "late_count": 0}
            from app.strategies import MAIN_TF
            main_tf = {k: MAIN_TF.get(k, "1h" if k == "adx_stochrsi" else "4h") for k in STRATEGY_NAMES}
            # 「全部策略合計」不含實驗（只回測）策略
            trades = [as_ret(dict(t, status="CLOSED")) for t in rep["trades"] if t["strategy"] not in BT_OFF_PAGE
                      and t["tf"] == main_tf.get(t["strategy"]) and (not market or t["market"] == market)
                      and (not strategy or t["strategy"] == strategy)]
            keys = [x["strategy"] for x in rep["summary"] if x["strategy"] not in BT_OFF_PAGE]
            per = {k: summarise([t for t in trades if t["strategy"] == k]) for k in keys}
            for v in per.values():
                v.pop("equity"), v.pop("monthly")
            # 各策略列照算；只有「全部策略合計」不含實驗（只回測）策略（v0.4.42 修正：之前連各策略列也被濾掉，顯示 0 筆）
            total = trades if strategy else [t for t in trades if t["strategy"] not in EXPERIMENTAL]
            return {"mode": mode, "market": market, "available": True, "run_id": rep.get("run_id"),
                    "summary": summarise(total), "by_strategy": per, "recent": [], "late_count": 0}
        since = int(store.get_meta("paper_since") or 0)
        # 使用者 2026-12-11：遲到訊號不開單、不算績效，也不顯示在最近訊號（資料庫照留）
        # 使用者 2026-12-13：黃金、原油改為只看圖表：舊紀錄保留但不顯示、不算進績效
        sigs = [as_ret(x) for x in store.signals(market=market, strategy=strategy, mode="live")
                if not off_page(x["market"], x.get("params"))]
        late_n = len([x for x in store.signals(market=market, strategy=strategy, mode="late")
                      if not off_page(x["market"], x.get("params"))])
        opened = [x for x in sigs if x["detected_at"] >= since and (x.get("params") or {}).get("paper")]
        paper = [x for x in opened if not (x.get("params") or {}).get("trial") and not (x.get("params") or {}).get("radar_paper")]
        radar_sigs = [x for x in opened if (x.get("params") or {}).get("radar_paper")]
        trial_sigs = [x for x in opened if (x.get("params") or {}).get("trial")]
        watch = [x for x in sigs if x not in opened]
        # 試驗組（樣本不足但使用者指定開模擬單）：損益另計，附回測樣本數與門檻
        rep = store.backtest_report()
        bt_n = {}
        if report_ok(rep):
            bt_n = {x["strategy"]: ((x.get("wf") or {}).get("checks") or [{}])[-1].get("value") for x in rep["summary"]}
        trial = {}
        for k in settings.paper_trial:
            sm = summarise([x for x in trial_sigs if x["strategy"] == k])
            sm.pop("equity"), sm.pop("monthly")
            trial[k] = {"name": STRATEGY_NAMES.get(k, k), "summary": sm, "backtest_n": bt_n.get(k),
                        "need": WF_MIN_TOTAL, "verdict": _validation(store).get(k, "尚未驗證")}
        def tp1_win(sm: dict, rows: list[dict]) -> dict:
            """雷達小幣（JIM 2026-12-20）：碰到 TP1 就算勝，之後保本或止損也一樣；進行中但已碰 TP1 的也算勝。
            損益金額照實際出場，不改。主幣統計不用這個口徑。"""
            done = [x for x in rows if x["status"] == "CLOSED" and x["net_r"] is not None]
            hit_open = [x for x in rows if x["status"] == "OPEN" and x.get("tp1_hit")]
            wins = sum(1 for x in done if x.get("tp1_hit")) + len(hit_open)
            n = len(done) + len(hit_open)
            sm.update(tp1_wins=wins, tp1_losses=n - wins, tp1_open_hit=len(hit_open),
                      tp1_win_rate=round(wins / n, 4) if n else None,
                      # v0.4.117（JIM 2026-12-21）：進行中單的 id，網頁用 /api/open 的現價浮動損益加總
                      open_ids=[x["id"] for x in rows if x["status"] == "OPEN"],
                      # TP1 已落袋（進行中、已碰 TP1 的單已出場那一段），算進合計損益
                      tp1_banked=round(sum(tp1_realized(x, settings.costs) or 0 for x in hit_open), 6))
            return sm
        rsum = tp1_win(summarise(radar_sigs), radar_sigs)
        rsum.pop("monthly")   # equity 留著：小幣績效區塊自己畫累積曲線（v0.4.167）
        rper = {}
        for k in sorted({x["strategy"] for x in radar_sigs}):
            rows = [x for x in radar_sigs if x["strategy"] == k]
            sm = tp1_win(summarise(rows), rows)
            sm.pop("equity"), sm.pop("monthly")
            rper[k] = {"name": STRATEGY_NAMES.get(k, k), "summary": sm}
        per = {k: summarise([x for x in paper if x["strategy"] == k]) for k in STRATEGIES}
        for v in per.values():
            v.pop("equity"), v.pop("monthly")
        recent = sorted(sigs, key=lambda x: (x["bar_ts"], x["id"]), reverse=True)[:30]
        return {"mode": mode, "market": market, "available": bool(paper), "summary": summarise(paper),
                "by_strategy": per, "late_count": late_n, "watch_count": len(watch), "trial": trial,
                "radar_paper": {"summary": rsum, "by_strategy": rper} if SHOW_ALTS else None,
                "recent": [dict(_brief(x), archived=x["detected_at"] < since) for x in recent]}

    @app.get("/api/flows")
    def flows(market: str | None = None) -> dict:
        if market == "RADAR":
            rows = [f for f in store.flows(limit=200) if f["market"].startswith(radar.PREFIX)][:40]
        else:
            rows = [f for f in store.flows(market=market, limit=200) if not off_page(f["market"])][:40]
        return {"flows": rows}

    px_cache: dict[str, tuple[float, float]] = {}  # market -> (取得時間, 價格)
    PX_TTL = 5   # v0.4.126（JIM 2026-12-21「現價沒有即時更新」）：15 秒 → 5 秒
    bulk: dict = {"t": 0.0, "px": {}, "lock": asyncio.Lock()}   # 幣安全市場價快取

    async def _binance_all() -> dict[str, float]:
        """幣安全部合約最新價，一次請求、5 秒內共用（多個瀏覽器同時開也只打一次）。"""
        src = (state.get("sources") or {}).get("binance")
        if not src or not hasattr(src, "fetch_all_prices"):
            return {}
        async with bulk["lock"]:
            if time.time() - bulk["t"] >= PX_TTL:
                try:
                    bulk["px"] = await asyncio.wait_for(src.fetch_all_prices(), 6)
                    bulk["t"] = time.time()
                except Exception as e:  # noqa: BLE001
                    log.info("bulk price: %s", e)
                    bulk["px"], bulk["t"] = {}, 0.0
            return bulk["px"]

    async def _live_prices(markets: set[str]) -> dict[str, tuple[float | None, float | None]]:
        """持倉中標的的最新價：幣安的標的一次要全市場價（5 秒快取）；其他來源 5 秒內取過就用快取，
        否則向該市場目前的資料來源即時要價；要不到就退回排程掃描存下的報價。回傳 {market: (價格, 價格時間)}。"""
        st = store.market_status()
        srcs = state.get("sources") or {}
        allpx = await _binance_all() if markets else {}
        now = time.time()

        async def one(mk: str):
            hit = px_cache.get(mk)
            if hit and now - hit[0] < PX_TTL:
                return mk, (hit[1], hit[0])
            m, ms = MARKET_BY_KEY.get(mk), st.get(mk) or {}
            name = ms.get("source") if m and ms.get("source") in m.symbols else None
            if not name and srcs.get("binance") and (not m or "binance" in m.symbols):
                name = "binance"   # 已不在掃描名單的雷達幣（或來源未記錄）：直接向幣安要價，不用舊快照
            if name == "binance":
                p = allpx.get(m.symbols["binance"] if m else f"{mk}USDT")
                if p:
                    px_cache[mk] = (bulk["t"], p)
                    return mk, (p, bulk["t"])
            src = srcs.get(name)
            if src:
                try:
                    sym = m.symbols[name] if m else f"{mk}USDT"
                    if hasattr(src, "fetch_price"):
                        p = await asyncio.wait_for(src.fetch_price(sym), 6)
                    else:
                        p = (await asyncio.wait_for(src.fetch_ticker(sym), 6)).get("price")
                    if p:
                        px_cache[mk] = (time.time(), float(p))
                        return mk, (float(p), px_cache[mk][0])
                except Exception as e:  # noqa: BLE001
                    log.info("live price %s: %s", mk, e)
            p = (ms.get("ticker") or {}).get("price")
            return mk, (p, ms.get("checked_at") or ms.get("updated_at"))
        return dict(await asyncio.gather(*(one(mk) for mk in markets)))

    @app.get("/api/quotes")
    async def quotes() -> dict:
        """頂端報價列的即時價（v0.4.126，JIM 2026-12-21「現價沒有即時更新」）：
        報價列原本只用排程掃描（每 5 分鐘）存下的 ticker；現在網頁每 5 秒來這裡要最新成交價
        （與模擬持倉同一個 5 秒快取）。24h 漲跌用掃描時的 24h 開盤價換算；資金費率、OI 仍跟掃描。"""
        keys = {m.key for m in MARKETS if m.kind != "radar"}
        prices = await _live_prices(keys)
        st = store.market_status()
        out = {}
        for mk, (p, pts) in prices.items():
            t = (st.get(mk) or {}).get("ticker") or {}
            ch, old = t.get("change_24h_pct"), t.get("price")
            if p and old and ch is not None and ch > -100:
                ch = (p / (old / (1 + ch / 100)) - 1) * 100
            out[mk] = {"price": p, "price_ts": pts, "change_24h_pct": ch}
        return {"quotes": out, "at": int(time.time())}

    @app.get("/api/open")
    async def open_positions() -> dict:
        """模擬持倉：上線後發布、尚未出場的訊號，用即時價算浮動損益（已扣手續費、滑價、資金費率，
        與結算規則一致；TP1 已分批出場的單＝已實現部分（有 TP2 70%、無 TP2 50%）＋其餘浮動）。
        floats：所有進行中的即時訊號（含不開模擬單的）的浮動值，給「最近訊號」表用。"""
        sigs = [sg for sg in store.signals(status="OPEN") if sg["mode"] == "live"   # 遲到訊號不顯示（2026-12-11）
                and not off_page(sg["market"], sg.get("params"))]   # 只看圖表的標的（2026-12-13）、雷達小幣（2026-12-31）不顯示
        prices = await _live_prices({sg["market"] for sg in sigs})
        now = time.time()
        since = int(store.get_meta("paper_since") or 0)
        out, floats = [], {}
        for sg in sigs:
            price, pts = prices.get(sg["market"], (None, None))
            fp = float_pnl(sg, price, now, settings.costs) or {"float_r": None, "float_gross": None,
                                                                  "float_cost": None, "realized": None, "tp1_frac": None}
            floats[sg["id"]] = {**fp, "price": price, "price_ts": pts}
            if not (sg.get("params") or {}).get("paper") or sg["detected_at"] < since:
                continue  # 觀察訊號與舊規則的單不算模擬持倉
            m = MARKET_BY_KEY.get(sg["market"])
            out.append({**_brief(as_ret(sg)), **fp, "market_name": m.name if m else sg["market"],
                        "strategy_name": STRATEGY_NAMES.get(sg["strategy"], sg["strategy"]),
                        "price": price, "price_ts": pts, "exit_plan": sg["exit_plan"],
                        "tp2": sg["tp2"], "tp3": sg["tp3"], "detected_at": sg["detected_at"]})
        out.sort(key=lambda x: x["detected_at"], reverse=True)
        return {"positions": out, "floats": floats, "at": int(now)}

    @app.get("/api/feed")
    def feed(limit: int = Query(60, ge=1, le=200)) -> dict:
        """通知中心：即時／遲到訊號＋資金異動，新的在前。"""
        val = _validation(store)
        items = []
        for sg in store.signals(mode="live"):   # 遲到訊號不通知、不顯示（使用者 2026-12-11）
            if off_page(sg["market"], sg.get("params")):
                continue   # 只看圖表的標的（2026-12-13）、雷達小幣（2026-12-31）
            m = MARKET_BY_KEY.get(sg["market"]) or RETIRED_BY_KEY.get(sg["market"])
            v = val.get(sg["strategy"], "尚未驗證")
            low = v != "通過" or (m is not None and m.kind == "radar")
            items.append({"type": "signal", "id": sg["id"], "ts": sg["detected_at"], "market": sg["market"],
                          "market_name": m.name if m else sg["market"], "direction": sg["direction"],
                          "market_kind": m.kind if m else "radar",
                          "title": STRATEGY_NAMES.get(sg["strategy"], sg["strategy"]),
                          "strategy": sg["strategy"], "tf": sg["tf"], "bar_close_ts": sg["bar_close_ts"],
                          "source": sg["source"],
                          "verdict": v, "low_confidence": low, "late": sg["mode"] == "late",
                          "poor_location": (sg.get("params") or {}).get("location_ok") is False,
                          "grade": (sg.get("params") or {}).get("grade"),
                          "paper": bool((sg.get("params") or {}).get("paper")),
                          "trial": bool((sg.get("params") or {}).get("trial")),
                          "confidence": (sg.get("params") or {}).get("confidence"),
                          "checks_n": len((sg.get("params") or {}).get("checks") or []) or None,
                          "paper_reason": (sg.get("params") or {}).get("paper_reason"),
                          "radar_paper": bool((sg.get("params") or {}).get("radar_paper")),
                          "score": (sg.get("params") or {}).get("score"),
                          "tp2": sg["tp2"], "tp3": sg["tp3"],
                          "exit_plan": sg["exit_plan"], "max_hold_bars": sg["max_hold_bars"],
                          "location": (sg.get("params") or {}).get("location"),
                          "entry": sg["entry"], "stop": sg["stop"], "tp1": sg["tp1"],
                          "status": sg["status"], "net_r": as_ret(sg)["net_r"]})
        for f in store.flows(limit=max(limit, 200)):
            if off_page(f["market"]):
                continue
            items.append({"type": "flow", "id": f["id"], "ts": f["ts"], "market": f["market"],
                          "market_name": (f["market"][len(radar.PREFIX):] + "（雷達）") if f["market"].startswith(radar.PREFIX)
                          else (MARKET_BY_KEY[f["market"]].name if f["market"] in MARKET_BY_KEY else f["market"]),
                          "direction": f["direction"], "title": f["label"], "chased": f["chased"],
                          "detail": f["reasons"][0] if f["reasons"] else ""})
        items.sort(key=lambda x: x["ts"], reverse=True)
        return {"items": items[:limit], "channels": _channels(settings), "bt_stats": _bt_stats(store)}

    @app.get("/api/radar")
    def radar_view() -> dict:
        raw = store.get_meta("radar")
        from app import r013
        evs = json.loads(store.get_meta("r013_ignite") or "[]")
        cost = 2 * (settings.costs.fee_rate + settings.costs.slippage_rate)
        ignite = {"stats": r013.ignite_stats(evs, cost), "events": list(reversed(evs[-30:])),
                  "since": evs[0]["ts"] if evs else None,
                  "rules": {"chg": r013.IGNITE_CHG, "vol_x": r013.IGNITE_VOL_X, "crowd_min": r013.CROWD_MIN,
                            "funding": r013.CROWD_FUNDING, "premium": r013.CROWD_PREMIUM,
                            "top_ls": r013.CROWD_TOP_LS, "oi_24h": r013.CROWD_OI_24H}}
        return {"ignite": ignite, "radar": json.loads(raw) if raw else None, "enabled": settings.radar_enabled,
                "watchlist": [m.key for m in MARKETS if m.kind == "watch"],
                "tracked": [{"key": m.key, "status": store.market_status().get(m.key)} for m in MARKETS if m.kind == "radar"]}

    @app.get("/api/scorecard")
    def scorecard() -> dict:
        """R013 I-041 訊號實測計分卡：上線後模擬單（近 30 天、全期）的命中率與平均損益。"""
        from app import r013
        since = int(store.get_meta("paper_since") or 0)
        sigs = [as_ret(x) for x in store.signals(mode="live") if x["detected_at"] >= since
                and not off_page(x["market"], x.get("params"))]
        paper = [x for x in sigs if (x.get("params") or {}).get("paper") and not (x.get("params") or {}).get("trial")
                 and not (x.get("params") or {}).get("radar_paper")]
        names = {k: STRATEGY_NAMES.get(k, k) for k in STRATEGIES}
        return {"rows": r013.live_scorecard(paper, int(time.time()), names)}

    def _bt_choices() -> list[str]:
        """可回測的幣：固定＋自選（黃金、原油只看圖表，雷達幣名單會變，都不列）。"""
        return [m.key for m in MARKETS if m.kind in ("core", "watch")]

    @app.post("/api/backtest/run")
    async def backtest_run(body: dict | None = Body(None)) -> dict:
        if _running():
            raise HTTPException(409, "回測正在執行中")
        last = bt["started_at"] or 0
        if bt["status"] == "done" and time.time() - last < 180:
            raise HTTPException(429, f"剛跑完，{int(180 - (time.time() - last))} 秒後才能再執行")
        if "sources" not in state:
            raise HTTPException(503, "服務尚未就緒")
        choices = _bt_choices()
        want = [str(k).upper() for k in ((body or {}).get("markets") or [])]
        bad = [k for k in want if k not in choices]
        if bad:
            raise HTTPException(400, f"這些幣不能回測：{'、'.join(bad)}")
        if body is not None and "markets" in body and not want:
            raise HTTPException(400, "請至少勾選一個幣")
        sel = [k for k in choices if k in want] if want else None
        bt["task"] = asyncio.create_task(backtest_job("網頁按鈕", sel))
        return {"ok": True}

    @app.post("/api/backtest/cancel")
    async def backtest_cancel() -> dict:
        if not _running():
            raise HTTPException(409, "目前沒有執行中的回測")
        bt["cancel"] = True
        bt["progress"] = "中止中…"
        await _stop_proc()
        return {"ok": True}

    @app.get("/api/backtest/diagnostics")
    def backtest_diagnostics() -> dict:
        """最近一次完成執行的交易明細拆解（不重跑；舊版程式的報告也能看，會標示）。"""
        rep = store.backtest_report()
        if not rep or not rep.get("trades"):
            return {"run": None, "items": []}
        return {"run": {k: rep.get(k) for k in ("run_id", "finished_at", "code_version", "synthetic", "markets")},
                "current": report_ok(rep),
                "items": [x for x in diagnose(rep) if x["strategy"] not in BT_OFF_PAGE]}

    @app.get("/api/backtest/runs")
    def backtest_runs() -> dict:
        runs = json.loads(store.get_meta("backtest_runs") or "[]")
        for r in runs:
            # 固定倉位後只認 total_ret（占倉位報酬率合計）；舊紀錄沒有就不顯示金額
            r["summary"] = [dict(x, total_r=x.get("total_ret"),
                                 verdict=user_verdict(x.get("n", 0), x.get("total_ret")) if "total_ret" in x else x.get("verdict"))
                            for x in r.get("summary", []) if x["strategy"] not in BT_OFF_PAGE]
            r["current"] = r["code_version"] == CODE_VERSION and r.get("status", "完成") == "完成"
        return {"runs": list(reversed(runs))}

    @app.get("/api/backtest/status")
    def backtest_status() -> dict:
        rep = store.backtest_report()
        valid = report_ok(rep)
        info = None
        if valid:
            info = {k: rep.get(k) for k in ("run_id", "started_at", "finished_at", "trigger", "costs", "code_version",
                                             "markets", "scope", "data", "synthetic", "is_fraction")}
        return {"status": "running" if _running() else bt["status"], "progress": bt["progress"],
                "started_at": bt["started_at"], "now": int(time.time()), "cancelling": bt["cancel"] and _running(),
                "error": bt["error"], "last_run": info, "choices": _bt_choices(),
                "default_markets": _bt_choices(),   # 網頁預設全選（使用者「全都加進去」）；.env 的 BACKTEST_MARKETS 只管指令列
                "stale_report": bool(rep and not valid)}

    @app.get("/api/backtest")
    def backtest() -> dict:
        rep = store.backtest_report()
        if rep and not report_ok(rep):
            rep = None  # 舊版報告，等新版驗證跑完
        if rep:
            trades = rep.get("trades") or []
            out = {k: v for k, v in rep.items() if k not in ("trades", "summary", "rows")}
            out["summary"] = []
            for x in rep["summary"]:
                if x["strategy"] in BT_OFF_PAGE:
                    continue
                ts = [as_ret(t) for t in trades if t["strategy"] == x["strategy"] and t["tf"] == x["tf"]]
                wf = wf_detail(ts, min((t["bar_close_ts"] for t in ts), default=0),
                               max((t["bar_close_ts"] for t in ts), default=1), WF_MIN_TOTAL)
                x = dict(x, verdict=user_verdict(len(ts), sum(t.get("net_r") or 0 for t in ts)),
                         strict_verdict=wf["verdict"], detail=wf)
                x.pop("grades", None)
                # 各市場一致性：每個市場後 30% 的平均是賺是賠（參考用，不在通過標準內）
                mk = {}
                for t in ts:
                    if t["oos"]:
                        mk.setdefault(t["market"], []).append(t["net_r"])
                x["oos_markets"] = {k: {"n": len(v), "avg": sum(v) / len(v)} for k, v in sorted(mk.items())}
                # 止損幅度（進場到 SL 的 %）：這次回測實際訊號的中位數，整體與各市場
                def _med(v):
                    v = sorted(v)
                    return round(v[len(v) // 2], 2) if v else None
                rp = [t["risk_pct"] for t in ts if t.get("risk_pct")]
                bym: dict = {}
                for t in ts:
                    if t.get("risk_pct"):
                        bym.setdefault(t["market"], []).append(t["risk_pct"])
                # 成本拆解（占倉位比例，網頁乘上每筆倉位）：手續費、滑價為來回固定；資金費率依持有時間
                cm = rep.get("costs") or {}
                if ts:
                    n = len(ts)
                    hold = sum(t.get("hold_h") or 0 for t in ts) / n
                    fee, slip = 2 * cm.get("fee_rate", 0), 2 * cm.get("slippage_rate", 0)
                    fund = cm.get("funding_rate_8h", 0) * hold / 8
                    gross = sum(t.get("gross_r") or 0 for t in ts) / n
                    net = sum(t.get("net_r") or 0 for t in ts) / n
                    wins = sorted(t["net_r"] for t in ts if (t.get("net_r") or 0) > 0)
                    losses = sorted(t["net_r"] for t in ts if (t.get("net_r") or 0) <= 0)
                    x["dist"] = {"max_win": wins[-1] if wins else None, "max_loss": losses[0] if losses else None,
                                 "med_win": wins[len(wins) // 2] if wins else None,
                                 "med_loss": losses[len(losses) // 2] if losses else None,
                                 "n_win": len(wins), "n_loss": len(losses)}
                    x["cost_split"] = {"gross": gross, "net": net, "cost": gross - net, "fee": fee, "slip": slip,
                                       "funding": fund, "hold_h": round(hold, 1)}
                x["sl_pct"] = {"median": _med(rp), "p90": round(sorted(rp)[int(len(rp) * 0.9)], 2) if rp else None,
                               "markets": {k: _med(v) for k, v in sorted(bym.items())}}
                out["summary"].append(x)
            out["rows"] = []
            for r in rep["rows"]:
                if r["strategy"] in BT_OFF_PAGE:
                    continue
                ts = [as_ret(t) for t in trades if t["strategy"] == r["strategy"] and t["tf"] == r["tf"] and t["market"] == r["market"]]
                if "in_sample" in r:
                    r = dict(r, detail=verdict_detail([t for t in ts if not t["oos"]], [t for t in ts if t["oos"]], MIN_OOS))
                out["rows"].append(r)
            # R013 提前出場對照：停用的策略不列；合計那列含停用策略，也不列
            r13 = out.get("r013") or {}
            if r13.get("exit_compare"):
                ec = r13["exit_compare"]
                out["r013"] = {**r13, "exit_compare": {**ec, "rows": [b for b in ec.get("rows") or []
                                                                      if b["strategy"] not in BT_OFF_PAGE | {"all"}]}}
            rep = out
        return {"report": rep}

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
        return {**as_ret(s), "strategy_name": STRATEGY_NAMES.get(s["strategy"], s["strategy"]),
                "market_name": _mk(s["market"]).name if _mk(s["market"]) else s["market"],
                "market_kind": _mk(s["market"]).kind if _mk(s["market"]) else "radar",
                "funding": _funding_text(s), "candles": window}

    def _mk(key: str):
        return MARKET_BY_KEY.get(key) or RETIRED_BY_KEY.get(key)   # 已移出主幣的舊紀錄照原本名稱顯示

    def _funding_text(s: dict) -> str:
        """使用者 2026-12-15：詳情視窗顯示目前資金費率（與 Telegram 開單通知同一套文字）。抓不到就空字串。
        已出場的訊號不算「這筆每期付/收多少 U」。"""
        from app.alerts import _funding_line
        try:
            flow = (store.market_status().get(s["market"]) or {}).get("flow") or {}
            open_ = s.get("exit_reason") is None and s.get("mode") != "backtest"
            line = _funding_line(s, flow, settings.position_u if open_ else 0)
        except Exception:  # noqa: BLE001
            return ""
        return line.removeprefix("資金費率：")

    @app.get("/api/chart/{market}")
    async def chart(market: str, tf: str = Query("4h", pattern="^(1h|4h|1d)$"),
                    bars: int = Query(180, ge=40, le=500)) -> dict:
        """幣種圖表頁：K 線、成交量、MACD、歷史訊號與結果、目前訊號價位、綜合判斷摘要（全部用已收盤 K 線計算）。"""
        from app.chart import chart_payload
        if market not in MARKET_BY_KEY:
            raise HTTPException(404, "unknown market")
        m = MARKET_BY_KEY[market]
        st = store.market_status().get(market) or {}
        src = st.get("source")
        if not src:
            return {"market": market, "name": m.name, "tf": tf, "candles": [], "note": "還沒有行情資料"}
        now = int(time.time())
        c4 = store.load_candles(src, market, "4h", 3000)
        c1 = []
        if tf == "1h":
            c1 = store.load_candles(src, market, "1h", 1200)
            fresh_need = not c1 or now - c1[-1].ts > 2 * 3600 or len(c1) < 400
            sources = state.get("sources") or {}
            if fresh_need and src in sources and src in m.symbols:
                try:  # 1H 平常只在評分確認時抓；看圖時補抓（小量、存起來）
                    fresh = await sources[src].fetch_klines(m.symbols[src], "1h", 500)
                    if fresh:
                        store.upsert_candles(src, market, "1h", fresh)
                        c1 = store.load_candles(src, market, "1h", 1200)
                except Exception as e:  # noqa: BLE001
                    log.warning("chart 1h %s: %s", market, e)
        sigs = [] if m.kind == "chart" else [x for x in store.signals(market=market) if x["mode"] != "late"
                                             and not off_page(market, x.get("params"))]   # 即時與歷史回測訊號都標（回測的用空心標記）；遲到的不顯示（2026-12-11）
        payload = chart_payload(tf, c4, c1, sigs, bars, now, STRATEGY_NAMES)
        if m.kind == "chart":  # 只看圖的標的（黃金、原油）不跑策略，不畫策略均線
            payload["vegas"] = None
        return {"market": market, "name": m.name, "kind": m.kind, "source": src, "ticker": st.get("ticker"),
                "panel": None if m.kind == "chart" else st.get("panel"), "liq": st.get("liq"), "volflat": st.get("volflat"),
                **payload}

    @app.get("/")
    def index() -> HTMLResponse:
        # 每次更新後瀏覽器都要拿到新版頁面與程式：首頁不快取，靜態檔網址帶版本號
        from app import __version__
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
            html = f.read()
        tag = f"{__version__}-{os.environ.get('GIT_COMMIT', '')[:7]}"
        html = html.replace('/static/app.js"', f'/static/app.js?v={tag}"').replace('/static/styles.css"', f'/static/styles.css?v={tag}"')
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.middleware("http")
    async def _no_stale_static(request, call_next):
        resp = await call_next(request)
        if request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _health(store: Store, settings: Settings) -> dict:
    from app.health import checks
    from app.engine import TF_SECONDS
    return checks(store, settings, int(time.time()), TF_SECONDS[settings.timeframe])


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
    if not report_ok(rep):
        return {}  # 舊版程式產生的報告不算數，等重跑
    return {s["strategy"]: s["verdict"] for s in rep.get("summary", []) if s["tf"] == "4h"}


def _bt_stats(store: Store) -> dict:
    """最近一次完成的回測（使用者：自動抓最後一次）：各策略、全部市場合計的勝率與平均每筆（R，網頁換成 U）。"""
    rep = store.backtest_report()
    if not rep or not rep.get("summary"):
        return {}
    out = {}
    by: dict = {}
    for t in rep.get("trades") or []:
        if t["strategy"] not in RETIRED and t.get("net_r") is not None:
            by.setdefault(t["strategy"], []).append(as_ret(t))
    for k, ts in by.items():
        n = len(ts)
        out[k] = {"n": n, "win_rate": round(sum(1 for t in ts if t["net_r"] > 0) / n, 4),
                  "avg_r": sum(t["net_r"] for t in ts) / n,
                  "run_id": rep.get("run_id"), "finished_at": rep.get("finished_at")}
    return out


def _one_time_cleanup(store: Store) -> None:
    """使用者 2026-12-09 要求刪除：ENA 空單（Vegas＋量能，進場 0.10615，止損 +16.2%，切換新規則前產生）。只執行一次。"""
    # v0.4.26：每次啟動都檢查（不再只跑一次），條件放寬：ENA、Vegas＋量能、空單、進場約 0.10615（±0.2%）、12/08～12/10
    ids = [s["id"] for s in store.signals(strategy="vegas_vol", include_hidden=True)
           if "ENA" in s["market"].upper() and s["direction"] == "SHORT"
           and abs(s["entry"] / 0.10615 - 1) < 0.002 and 1796659200 <= s["bar_close_ts"] <= 1796918400]
    n = store.delete_signals(ids)
    store.set_meta("cleanup_ena_20261209", str(int(store.get_meta("cleanup_ena_20261209") or 0) + n))
    if n:
        log.info("deleted %d ENA signal(s) at user request", n)
    # 同日：取消 D 試驗組 → 既有試驗組模擬單改為觀察（不開單、不計損益）
    for s in store.signals(strategy="model_d"):
        p = s.get("params") or {}
        if p.get("trial"):
            store.set_params(s["id"], {**p, "trial": False, "paper": False, "paper_reason": "觀察：試驗組已取消（使用者 2026-12-09）"})
    # 使用者 2026-12-11：遲到訊號不開模擬單 → 之前已開的遲到單改為觀察（不算績效、不在模擬持倉；訊號紀錄保留）
    for s in store.signals(mode="late", include_hidden=True):
        p = s.get("params") or {}
        if p.get("paper") or p.get("paper_if_pass"):
            store.set_params(s["id"], {**p, "paper": False, "paper_if_pass": False, "radar_paper": False,
                                       "paper_reason": "觀察：遲到（偵測晚於收盤 15 分鐘），不開模擬單（使用者 2026-12-11）"})


CLOSE_SCAN_DELAY_SEC = 10   # 收盤後等幾秒再掃，讓交易所把剛收完的 K 線定稿


def next_scan_wait(now: float, tf_sec: int, interval: int, delay: int = CLOSE_SCAN_DELAY_SEC) -> float:
    """下一輪掃描前要睡多久：平時 interval 秒；若下一根 K 線收盤（＋delay 秒）比那更早到，就睡到那時。"""
    wake = (int(now) // tf_sec + 1) * tf_sec + delay
    if now < wake - tf_sec:          # 剛收盤、還沒到 delay 秒
        wake -= tf_sec
    return max(1.0, min(float(interval), wake - now))


def _brief(s: dict) -> dict:
    keys = ("id", "market", "strategy", "direction", "mode", "bar_close_ts", "entry", "stop",
            "tp1", "tp2", "tp3", "exit_plan", "max_hold_bars", "tf", "status", "tp1_hit", "best_tp", "exit_reason", "net_r", "ambiguous", "source")
    out = {k: s[k] for k in keys}
    out["poor_location"] = (s.get("params") or {}).get("location_ok") is False
    p = s.get("params") or {}
    out["grade"] = p.get("grade")
    out["paper"] = bool(p.get("paper"))
    out["checks_n"] = len(p.get("checks") or []) or None
    out["paper_reason"] = p.get("paper_reason")
    out["radar_paper"] = bool(p.get("radar_paper"))
    out["trial"] = bool(p.get("trial"))
    out["confidence"] = p.get("confidence")
    out["score"] = p.get("score")
    out["mtf"] = p.get("mtf")
    out["cvd"] = p.get("cvd")
    return out
