"""策略驗證：用交易所真實歷史 K 線回測所有候選策略。

- 規則與即時引擎相同；成本（手續費、滑價、資金費率）照算；同 K 線先後不明一律算止損。
- 同一市場同一策略一次只持有一筆。
- 依時間切成樣本內（前 70%）與樣本外（後 30%）。參數一律沿用原文或固定值，沒有針對資料調參，
  樣本外是用來檢查「是否只是剛好在某段行情有效」。
- 判定：樣本外至少 15 筆且樣本內、樣本外的平均 R（扣成本）都 > 0 → 通過；樣本外不足 15 筆 → 樣本不足；其餘 → 未通過。

用法（在主機上）：sudo docker compose exec app python -m app.backtest
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from datetime import datetime

import httpx

from app.config import Settings, load_settings
from app.grading import grade
from app.indicators import Candle
from app.markets import MARKETS, set_watchlist
from app.state import grade_signal
from app.metrics import TAIPEI, summarise
from app.sources.base import TF_SECONDS, SourceError
from app.store import Store
from app.strategies import ALL_DETECTORS, BACKTEST_PLAN, EXIT_FLAGS, STRATEGY_NAMES

HISTORY = {"1h": 17520, "4h": 9000, "1d": 2000}
WARMUP = {"1h": 900, "4h": 700, "1d": 100}
IS_FRACTION = 0.7
MIN_OOS = 15          # 單一市場
MIN_OOS_POOLED = 30   # 策略合計（上線判定用）


def simulate(strategy: str, candles: list[Candle], tf: str, settings: Settings) -> list[dict]:
    tf_sec = TF_SECONDS[tf]
    sigs = ALL_DETECTORS[strategy](candles)
    flags = EXIT_FLAGS[strategy](candles) if strategy in EXIT_FLAGS else None
    trades: list[dict] = []
    busy_until = 0
    for s in sigs:
        if s.bar_index < WARMUP[tf] - 1:
            continue
        bar_close = s.bar_ts + tf_sec
        if bar_close < busy_until:
            continue
        ef = None
        if flags is not None:
            ef = (flags[0] if s.direction == "LONG" else flags[1])[s.bar_index + 1:]
        o = grade(s.direction, s.entry, s.stop, s.tp1, s.tp2, s.tp3, s.exit_plan, s.max_hold_bars,
                  candles[s.bar_index + 1:], tf_sec, settings.costs, exit_flags=ef)
        if o.status != "CLOSED":
            break  # 資料尾端尚未結束的部位不計入
        busy_until = o.exit_ts or bar_close
        g = grade_signal(candles[: s.bar_index + 1], s.direction, strategy)
        trades.append({"bar_close_ts": bar_close, "direction": s.direction, "status": "CLOSED",
                       "grade": g["grade"],
                       "exit_ts": o.exit_ts, "net_r": o.net_r, "gross_r": o.gross_r,
                       "tp1_hit": o.tp1_hit, "best_tp": o.best_tp, "ambiguous": o.ambiguous,
                       "exit_reason": o.exit_reason})
    return trades


def _brief(m: dict) -> dict:
    return {k: m[k] for k in ("closed", "tp1_rate", "win_rate", "avg_r", "avg_gross_r", "total_r",
                              "max_drawdown_r", "ambiguous")}


def evaluate(trades: list[dict], cut_ts: int) -> dict:
    ins = [t for t in trades if t["bar_close_ts"] < cut_ts]
    oos = [t for t in trades if t["bar_close_ts"] >= cut_ts]
    mi, mo, ma = summarise(ins), summarise(oos), summarise(trades)
    if mo["closed"] < MIN_OOS:
        verdict = "樣本不足"
    elif (mi["avg_r"] or 0) > 0 and (mo["avg_r"] or 0) > 0:
        verdict = "通過"
    else:
        verdict = "未通過"
    return {"in_sample": _brief(mi), "out_of_sample": _brief(mo), "all": _brief(ma),
            "verdict": verdict}


async def load_history(store: Store, sources: dict, market, tf: str, settings: Settings,
                       log=print) -> tuple[str | None, list[Candle]]:
    order = [s for s in settings.sources if s in sources and s in market.symbols]
    for name in order:
        try:
            data = await sources[name].fetch_klines(market.symbols[name], tf, HISTORY[tf])
        except SourceError as e:
            log(f"  {market.key} {tf} {name}：{e}")
            continue
        if data:
            return name, data
    return None, []


def market_rows(m, hist: dict, settings: Settings) -> tuple[list[dict], dict]:
    """單一市場：hist = {tf: (source, candles)} → (各策略明細列, {(策略, 週期): 交易})。"""
    rows: list[dict] = []
    pooled: dict[tuple[str, str], list[dict]] = {}
    now = int(time.time())
    for strategy, tf in BACKTEST_PLAN:
        src, candles = hist.get(tf, (None, []))
        candles = [c for c in candles if c.ts + TF_SECONDS[tf] <= now]
        row = {"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "tf": tf,
               "market": m.key, "source": src, "bars": len(candles)}
        if len(candles) < WARMUP[tf] + 200:
            row.update({"verdict": "資料不足", "note": f"歷史只有 {len(candles)} 根"})
            rows.append(row)
            continue
        start, end = candles[WARMUP[tf]].ts, candles[-1].ts
        cut = int(start + IS_FRACTION * (end - start))
        trades = simulate(strategy, candles, tf, settings)
        row.update({"from": start, "to": end, "cut": cut, **evaluate(trades, cut)})
        rows.append(row)
        pooled[(strategy, tf)] = [{**t, "oos": t["bar_close_ts"] >= cut} for t in trades]
    return rows, pooled


def _months(trades: list[dict]) -> float:
    if not trades:
        return 1.0
    ts = [t["bar_close_ts"] for t in trades]
    return max(1.0, (max(ts) - min(ts)) / (30 * 86400))


def assemble(rows: list[dict], pooled: dict, settings: Settings) -> dict:
    summary = []
    n_markets: dict = {}
    for r in rows:
        if "in_sample" in r:
            n_markets[(r["strategy"], r["tf"])] = n_markets.get((r["strategy"], r["tf"]), 0) + 1
    for strategy, tf in BACKTEST_PLAN:
        trades = pooled.get((strategy, tf), [])
        ins = [t for t in trades if not t["oos"]]
        oos = [t for t in trades if t["oos"]]
        mi, mo = summarise(ins), summarise(oos)
        if mo["closed"] < MIN_OOS_POOLED:
            verdict = "樣本不足"
        elif (mi["avg_r"] or 0) > 0 and (mo["avg_r"] or 0) > 0:
            verdict = "通過"
        else:
            verdict = "未通過"
        grades = {}
        for gk in ("A", "B", "C"):
            gt = [t for t in trades if t.get("grade") == gk]
            gm = summarise(gt)
            months = _months(trades)
            grades[gk] = {"all": _brief(gm), "oos": _brief(summarise([t for t in gt if t["oos"]])),
                          "per_market_month": round(len(gt) / max(1, months * n_markets.get((strategy, tf), 1)), 2)}
        summary.append({"strategy": strategy, "strategy_name": STRATEGY_NAMES[strategy], "tf": tf,
                        "in_sample": _brief(mi), "out_of_sample": _brief(mo), "verdict": verdict,
                        "grades": grades})
    return {"generated_at": int(time.time()), "costs": settings.costs.snapshot(),
            "is_fraction": IS_FRACTION, "min_oos": MIN_OOS, "demo": settings.demo_mode,
            "markets": sorted({r["market"] for r in rows}), "rows": rows, "summary": summary}


def _merge(pooled: dict, part: dict) -> None:
    for k, v in part.items():
        pooled.setdefault(k, []).extend(v)


def run_all(histories: dict, settings: Settings) -> dict:
    """histories: {(market, tf): (source, candles)} → 報告。純計算。"""
    rows: list[dict] = []
    pooled: dict = {}
    for m in [x for x in MARKETS if x.kind != "radar"]:
        hist = {tf: v for (k, tf), v in histories.items() if k == m.key}
        r, p = market_rows(m, hist, settings)
        rows += r
        _merge(pooled, p)
    return assemble(rows, pooled, settings)


def to_markdown(rep: dict) -> str:
    def pct(x):
        return "—" if x is None else f"{x * 100:.0f}%"

    def r(x):
        return "—" if x is None else f"{x:+.2f}"
    t = datetime.fromtimestamp(rep["generated_at"], TAIPEI).strftime("%Y-%m-%d %H:%M")
    out = [f"# 策略驗證報告（{t} 台灣時間）", "",
           f"成本：手續費 {rep['costs']['fee_rate']*100:.3f}%、滑價 {rep['costs']['slippage_rate']*100:.3f}%（單邊），"
           f"資金費率每 8 小時 {rep['costs']['funding_rate_8h']*100:.3f}%。樣本內＝前 {int(rep['is_fraction']*100)}%，樣本外＝後 {100-int(rep['is_fraction']*100)}%。",
           "", "判定：樣本外筆數足夠，且樣本內與樣本外的平均 R（扣成本）都大於 0 才算「通過」。",
           "注意：同時測很多策略與市場，單一市場「通過」可能只是運氣；上線與否以「各策略合計」為準。",
           "", "## 各策略合計（所有市場）", "",
           "| 策略 | 週期 | 樣本內 筆數 | 樣本內 平均R | 樣本外 筆數 | 樣本外 TP1率 | 樣本外 最終勝率 | 樣本外 平均R | 樣本外 最大回撤R | 判定 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for s in rep["summary"]:
        i, o = s["in_sample"], s["out_of_sample"]
        out.append(f"| {s['strategy_name']} | {s['tf']} | {i['closed']} | {r(i['avg_r'])} | {o['closed']} | "
                   f"{pct(o['tp1_rate'])} | {pct(o['win_rate'])} | {r(o['avg_r'])} | {r(o['max_drawdown_r'])} | {s['verdict']} |")
    out += ["", "## 各市場明細", "",
            "| 策略 | 週期 | 市場 | 來源 | 期間 | 樣本內 筆數／平均R | 樣本外 筆數／平均R | 判定 |",
            "|---|---|---|---|---|---|---|---|"]
    for x in rep["rows"]:
        if "in_sample" not in x:
            out.append(f"| {x['strategy_name']} | {x['tf']} | {x['market']} | {x['source'] or '—'} | — | — | — | {x['verdict']}（{x.get('note','')}） |")
            continue
        f = datetime.fromtimestamp(x["from"], TAIPEI).strftime("%Y-%m")
        to = datetime.fromtimestamp(x["to"], TAIPEI).strftime("%Y-%m")
        i, o = x["in_sample"], x["out_of_sample"]
        out.append(f"| {x['strategy_name']} | {x['tf']} | {x['market']} | {x['source']} | {f}～{to} | "
                   f"{i['closed']}／{r(i['avg_r'])} | {o['closed']}／{r(o['avg_r'])} | {x['verdict']} |")
    return "\n".join(out) + "\n"


async def run_backtest(settings: Settings, store: Store, sources: dict, log=print) -> dict:
    # 一次只把一個市場的歷史放進記憶體（1GB 主機），算完就丟
    tfs = sorted({tf for _, tf in BACKTEST_PLAN})
    rows: list[dict] = []
    pooled: dict = {}
    for m in [x for x in MARKETS if x.kind != "radar"]:  # 雷達幣名單會變，不納入驗證
        hist = {}
        for tf in tfs:
            src, data = await load_history(store, sources, m, tf, settings, log)
            hist[tf] = (src, data)
            log(f"  {m.key} {tf}：{src or '無資料'}，{len(data)} 根")
        r, p = await asyncio.to_thread(market_rows, m, hist, settings)
        rows += r
        _merge(pooled, p)
        del hist
    rep = assemble(rows, pooled, settings)
    store.set_meta("backtest_report", json.dumps(rep, ensure_ascii=False))
    os.makedirs(settings.data_dir, exist_ok=True)
    with open(os.path.join(settings.data_dir, "backtest-report.md"), "w", encoding="utf-8") as f:
        f.write(to_markdown(rep))
    return rep


def main() -> None:
    ap = argparse.ArgumentParser(description="策略驗證回測")
    ap.add_argument("--demo", action="store_true", help="使用合成資料（只測流程）")
    args = ap.parse_args()
    if args.demo:
        os.environ["DEMO_MODE"] = "1"
    settings = load_settings()
    set_watchlist(list(settings.watchlist), settings.max_watchlist)
    store = Store(settings.db_path)
    from app.api import build_sources

    async def go():
        async with httpx.AsyncClient(timeout=30) as client:
            rep = await run_backtest(settings, store, build_sources(settings, client))
        print(to_markdown(rep))

    asyncio.run(go())


if __name__ == "__main__":
    main()
