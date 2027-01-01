"""幣安 USDⓈ-M 合約自動下單（使用者 2026-12-19）。預設關閉，先在測試網驗證。

只跟「模擬持倉」同一批訊號下單（即時、params.paper=True），並且另外要全部通過：
  1. 資金費率不能和方向反太多：做多時費率（換算 8 小時）> +上限、做空時 < −上限就跳過（剛好等於放行）。
     主幣 TRADE_FUNDING_MAX（預設 0.01%，使用者 2026-12-20）、雷達小幣 TRADE_RADAR_FUNDING_MAX（預設 0.05%，使用者 2026-12-22）。費率中性或對我方有利一律放行（小幣每 1 小時結算的例外，見 2）。
  2. 每 1 小時結算資金費率的幣：主幣跳過；雷達小幣可下，但每小時單次費率（不換算）不分方向，絕對值超過 TRADE_RADAR_1H_FUNDING_MAX（預設 0.015%，使用者 2026-12-22）就跳過。
  3. 多周期共振 ≥ TRADE_MIN_MTF（預設 2/4，使用者 2026-12-22）；雷達小幣固定 4/4（使用者 2026-12-31，不讀 .env），
     主幣、小幣的共振標示是「不利」（做多遇新空增倉、做空遇新多增倉）就不下（TRADE_SKIP_ADVERSE，使用者 2026-12-22）。
  4. 資金流（CVD）標籤是「中性」或「有利」。
  5. 主幣週末不開單：台北時間週六 08:00 到週一 05:00（TRADE_CORE_WEEKEND_PAUSE，使用者 2026-12-21）；雷達小幣不受影響。
  6. 風控：總開關（.env 允許＋網頁／指令開關都要開）、同時持倉上限、今天（台北時間）已實現虧損上限、同幣已有部位不再開。
沒通過 → 不下單，但模擬單照開；跳過原因記在 live_trades，網頁顯示。

雷達小幣（v0.4.165，使用者 2026-12-31）：只做 Vegas＋量能、只做空；這些條件在出訊號時就先檢查（radar_gate），
沒通過就沒有訊號、模擬單、通知，也不會走到這裡。

下單流程（逐倉，TRADE_MARGIN_MODE；單向持倉模式）：
  設逐倉（v0.4.155 期間用全倉開的單維持原樣）＋槓桿 → 市價進場（名目 = 保證金 × 槓桿，主幣預設 3000 U × 5 = 15000 U）
  → 止損 STOP_MARKET（整個部位）→ TP1 TAKE_PROFIT_MARKET（只出 TP1 比例）→ 有 TP3 的方案再掛 TP3（整個部位）。
  止損／止盈價格與模擬單完全相同（只對齊到 tickSize）；進場價是實際成交價，所以 R 會和模擬單略有差距。
對帳（reconcile，有持倉時每 2 秒看部位數量，一變動就立刻做；另外每 10 秒、每輪掃描後也各做一次）：
  - 交易所部位變少（TP1 成交）→ 撤舊止損、改掛保本止損（進場價），對應模擬單的 TP1 後保本。
  - 模擬單已出場（趨勢反轉 RULE、持有到期 TIMEOUT 或任何出場）而交易所還有部位 → 市價平倉。
  - 進場後止損／止盈沒掛齊（orders.setup 還在）→ 補掛；掛不上或已越過止損 → 市價平倉（使用者 2026-12-29）。
  - 進場單沒收到明確回覆 → 用自訂編號查有沒有成交，成交就接手並補掛止損（使用者 2026-12-29）。
  - 交易所部位歸零 → 撤掉剩下的條件單，用成交紀錄算已實現損益（含手續費）。
機密：API key／secret 只從環境變數讀，不寫進程式、資料庫或 log。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import time
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode

import httpx

from app.config import Settings
from app.grading import tp1_fraction
from app.metrics import TAIPEI, tp1_realized
from app.resonance import note as mtf_note
from app.strategies import RADAR_MIN_MTF, STRATEGY_NAMES, COIN_STRATEGIES, FIVE_BAR_MARKETS, UTBOT_MARKETS, core_trades, radar_rule_reason

log = logging.getLogger("trader")

URLS = {"testnet": "https://demo-fapi.binance.com", "live": "https://fapi.binance.com"}
PUBLIC = "https://fapi.binance.com"   # 資金費率、結算週期一律看正式盤（測試網的費率不真實）
LIVE_CONFIRM = "I_UNDERSTAND"
CORE_3000_SINCE = 1798664400   # 2026-12-31 05:00（台北）起主幣每筆保證金 2000 → 3000 U（v0.4.163）；小幣當時已停，恢復後（v0.4.165）也是 3000，共用這個分界
NO_MARGIN = (-2018, -2019)   # 可用保證金不足，幣安拒絕開單
STOP_EXISTS = -4130       # 同方向已有一張「全部平倉」的止損／止盈單，不能再掛第二張
ENTRY_LOST_AFTER_S = 60   # 進場單回覆逾時，過這麼久幣安仍查不到這張單 → 確定沒成交
RECON_ALERT_AFTER = 6     # 對帳連續失敗幾次才推播（10 秒一次，約 1 分鐘）

FILL_RETRY_S = 1.0   # 成交紀錄還沒齊時，隔幾秒再問

SCHEMA = """
CREATE TABLE IF NOT EXISTS live_trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal_id INTEGER NOT NULL UNIQUE,
  market TEXT NOT NULL, symbol TEXT NOT NULL, direction TEXT NOT NULL, env TEXT NOT NULL,
  status TEXT NOT NULL,            -- SKIPPED / OPEN / CLOSED / ERROR
  reason TEXT NOT NULL DEFAULT '',
  qty REAL, entry REAL, stop REAL, tp1 REAL, tp3 REAL, tp1_qty REAL,
  be_moved INTEGER NOT NULL DEFAULT 0,
  orders TEXT NOT NULL DEFAULT '{}',
  created_at INTEGER NOT NULL, opened_at INTEGER, closed_at INTEGER,
  exit_reason TEXT, pnl_u REAL, fee_u REAL
);
"""


class BinanceError(Exception):
    def __init__(self, msg: str, code: int | None = None, status: int | None = None):
        super().__init__(msg)
        self.code = code
        self.status = status


# ------------------------------------------------------------------ helpers
class SkipTrade(Exception):
    """下單前就確定不能／不該下（合約沒上市、數量或精度不合規格等）→ 記「跳過」，不算錯誤。"""


def _dec(x: float | str) -> Decimal:
    return Decimal(str(x))


def floor_step(x: float, step: str) -> float:
    s = _dec(step)
    if s <= 0:
        return x
    return float((_dec(x) / s).to_integral_value(rounding=ROUND_DOWN) * s)


def round_tick(x: float, tick: str) -> str:
    t = _dec(tick).normalize()
    if t <= 0:
        return repr(x)
    v = (_dec(x) / t).quantize(Decimal(1), rounding=ROUND_HALF_UP) * t
    return f"{v:.{max(0, -t.as_tuple().exponent)}f}"


def fmt_qty(x: float, step: str) -> str:
    t = _dec(step).normalize()
    return f"{_dec(floor_step(x, step)):.{max(0, -t.as_tuple().exponent)}f}"


def tpe_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, TAIPEI).strftime("%Y-%m-%d")


def weekend_pause(ts: float) -> bool:
    """台北時間週六 08:00 起、到週一 05:00 前 → True（使用者 2026-12-21：主幣假日不開單）。"""
    d = datetime.fromtimestamp(ts, TAIPEI)
    wd, hm = d.weekday(), d.hour * 60 + d.minute   # 週一 = 0 … 週日 = 6
    return (wd == 5 and hm >= 8 * 60) or wd == 6 or (wd == 0 and hm < 5 * 60)


WEEKEND_TEXT = "主幣週末不開單（台北時間週六 08:00～週一 05:00）"


def funding_against(direction: str, rate_8h: float, limit: float) -> bool:
    """做多時費率為正（多方付錢）、做空時為負（空方付錢）且「超過」門檻 → 反太多（剛好等於門檻放行；
    使用者 2026-12-20 門檻改 0.01%＝幣安基準費率，基準本身不算反太多）。"""
    return rate_8h > limit + 1e-12 if direction == "LONG" else rate_8h < -limit - 1e-12


def check_filters(sig: dict, funding: dict | None, settings: Settings, min_mtf: int | None = None,
                  skip_adverse: bool = False, funding_max: float | None = None,
                  hourly_max: float | None = None) -> str | None:
    """四個下單條件。全部通過回傳 None，否則回傳跳過原因（中文）。
    min_mtf：共振門檻（None＝主幣的 trade_min_mtf；0＝不看幾個同向；雷達小幣固定 4）。
    skip_adverse：共振標示為「不利」就跳過（主幣、小幣）；沒有持倉變化標籤時無從判斷，放行。
    funding_max：資金費率上限（None＝主幣的 trade_funding_max；雷達小幣傳 trade_radar_funding_max）。
    hourly_max：每 1 小時結算的幣改用的上限，看每小時單次費率（不換算 8 小時）的絕對值（None＝這種幣不下，主幣）。"""
    funding_max = settings.trade_funding_max if funding_max is None else funding_max
    min_mtf = settings.trade_min_mtf if min_mtf is None else min_mtf
    p = sig.get("params") or {}
    d = sig["direction"]
    # 使用者 2026-12-22：止損 ≤ trade_max_stop_pct（5%）原倉位；5%～10% 照下但保證金減半（見 Trader._open）；
    # 超過 trade_hard_stop_pct（10%）仍然不下單
    if sig.get("entry"):
        sl = abs(sig["entry"] - sig["stop"]) / sig["entry"] * 100
        if sl > settings.trade_hard_stop_pct:
            return f"止損 {sl:.1f}% 超過 {settings.trade_hard_stop_pct:g}%"
    if not funding or funding.get("rate_8h") is None:
        return "拿不到資金費率"
    r = funding["rate_8h"]
    if int(funding.get("interval_h") or 8) == 1:
        if hourly_max is None:
            return "每 1 小時結算資金費率的幣，先跳過"
        if abs(r / 8) > hourly_max + 1e-12:   # rate_8h ÷ 8 ＝ 每小時單次費率
            return (f"資金費率每小時 {r / 8 * 100:+.4f}% 超過"
                    f"每小時結算小幣的上限 ±{hourly_max * 100:.3f}%")
    elif funding_against(d, r, funding_max):
        return f"資金費率 {r * 100:+.4f}%（8h）和方向反太多（上限 {funding_max * 100:.2f}%）"
    if min_mtf > 0:
        m = p.get("mtf") or {}
        if m.get("n") is None:
            return "沒有多周期共振資料"
        if m["n"] < min_mtf:
            return f"多周期共振 {m['n']}/{m.get('of', 4)} 未達 {min_mtf}/4"
    if skip_adverse and mtf_note(p.get("mtf"), d) == "不利":
        return f"多周期共振不利（{p['mtf']['tag']}）"
    c = p.get("cvd") or {}
    if not c.get("word"):
        return "沒有資金流資料"
    if c["word"] not in ("中性", "有利"):
        return f"資金流{c['word']}（{c.get('text', '')}）"
    return None


def _tag(sig: dict) -> str:
    """同一個幣有兩個策略下單，通知標出是 UT Bot 或五柱共振；MACD 柱背離與小幣的通知不變。"""
    return f"（{STRATEGY_NAMES[sig['strategy']]}）" if sig.get("strategy") in COIN_STRATEGIES else ""


def fmt_num(x: float) -> str:
    """給人看的數量：千分位、不用科學記號（3611150 → 3,611,150）。"""
    return f"{x:,.8f}".rstrip("0").rstrip(".")


def outcome_unknown(e: BinanceError) -> bool:
    """這個錯誤代表「不知道幣安有沒有收下這張單」（斷線、逾時、伺服器錯誤），不能當成沒下成功。"""
    return (e.status is None and e.code is None) or (e.status or 0) >= 500 or e.code in (-1000, -1006, -1007)


# ------------------------------------------------------------------ REST client
class BinanceFutures:
    """最小的簽名 REST 客戶端。key／secret 只放在物件裡，不輸出。"""

    def __init__(self, base: str, key: str, secret: str, client: httpx.AsyncClient):
        self.base, self._key, self._secret, self.client = base, key, secret, client

    async def __call__(self, method: str, path: str, params: dict | None = None, signed: bool = True) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {}
        if signed:
            params["timestamp"] = int(time.time() * 1000)
            params["recvWindow"] = 5000
            q = urlencode(params)
            sig = hmac.new(self._secret.encode(), q.encode(), hashlib.sha256).hexdigest()
            q += "&signature=" + sig
            headers["X-MBX-APIKEY"] = self._key
        else:
            q = urlencode(params)
        try:
            r = await self.client.request(method, f"{self.base}{path}?{q}", headers=headers)
        except httpx.HTTPError as e:
            raise BinanceError(f"連線失敗：{type(e).__name__}") from e
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code != 200:
            code = data.get("code") if isinstance(data, dict) else None
            msg = data.get("msg") if isinstance(data, dict) else r.text[:200]
            raise BinanceError(f"HTTP {r.status_code} {code}: {msg}", code=code, status=r.status_code)
        return data


Http = Callable[..., Awaitable[Any]]


# ------------------------------------------------------------------ trader
class Trader:
    def __init__(self, settings: Settings, store, http: Http | None = None,
                 public: Callable[[str, dict | None], Awaitable[Any]] | None = None,
                 notify: Callable[[str], Any] | None = None, now_fn: Callable[[], float] = time.time):
        self.s = settings
        self.store = store
        self.http = http
        self.public = public
        self.notify = notify
        self.now_fn = now_fn
        self._lock = asyncio.Lock()
        self._info: dict[str, dict] = {}
        self._info_at = 0.0
        self._ivs: dict[str, int] = {}
        self._ivs_at = 0.0
        self._pos_lock = asyncio.Lock()
        self._pos: list[dict] | None = None      # 網頁浮動損益用的部位快取
        self._pos_until = 0.0
        self._last_amt: dict[int, float] = {}    # row id -> 上次看到的部位數量
        self._recon_fail: dict[int, int] = {}    # row id -> 連續對帳失敗次數
        self._realized: dict[int, tuple[float, float | None, float]] = {}   # row id -> (剩餘數量, 已實現淨損益, 快取期限)
        with store.lock, store.conn:
            store.conn.executescript(SCHEMA)

    # ---------------------------------------------------------- state
    @property
    def env(self) -> str:
        return self.s.trade_env

    def blocked_reason(self) -> str | None:
        """總開關：.env 允許、網頁／指令開關打開、金鑰齊全；正式盤另外要確認字串。"""
        if not self.s.trade_enabled:
            return "未啟用（.env TRADE_ENABLED 不是 1）"
        if self.env not in URLS:
            return f"TRADE_ENV 設定錯誤：{self.env}"
        if self.env == "live" and self.s.trade_live_confirm != LIVE_CONFIRM:
            return "正式盤尚未確認（TRADE_LIVE_CONFIRM）"
        if not self.s.has_trade_keys:
            return "沒有設定 API 金鑰"
        if self.http is None:
            return "下單模組未連線"
        if self.store.get_meta("trade_switch") != "on":
            return "開關已關閉"
        return None

    def set_switch(self, on: bool) -> None:
        self.store.set_meta("trade_switch", "on" if on else "off")

    def rows(self, limit: int = 50, env: str | None = None) -> list[dict]:
        """最近紀錄；env 有給就只取該環境（正式盤不混入測試網的單）。"""
        out = []
        for r in self.store._all("SELECT * FROM live_trades WHERE ? IS NULL OR env=? ORDER BY id DESC LIMIT ?",
                                 (env, env, limit)):
            d = dict(r)
            d["orders"] = json.loads(d["orders"] or "{}")
            out.append(d)
        return out

    def page_rows(self, limit: int = 30) -> list[dict]:
        """面板的紀錄（目前環境）。使用者 2026-12-31「網頁只留主幣」：雷達小幣的舊紀錄不列；
        但真錢部位一定列出：持倉中的、以及進場回覆不明還在確認的，不論幾筆以前。"""
        from app.markets import off_page
        live = {r["id"] for r in self._open_rows() + self._unconfirmed_rows()}
        # v0.4.165：小幣新規則的單照列，更早的仍隱藏
        prm = {r["id"]: json.loads(r["params"] or "{}") for r in self.store._all(
            "SELECT t.id, s.params FROM live_trades t JOIN signals s ON s.id=t.signal_id"
            " WHERE t.env=? AND s.params LIKE '%radar_paper%'", (self.env,))}
        rows = [r for r in self.rows(-1, env=self.env) if r["id"] in live
                or not off_page(r["market"], prm.get(r["id"]))]
        return [r for i, r in enumerate(rows) if i < limit or r["id"] in live]

    def _open_rows(self) -> list[dict]:
        return [dict(r) | {"orders": json.loads(r["orders"] or "{}")}
                for r in self.store._all("SELECT * FROM live_trades WHERE status='OPEN' ORDER BY id")]

    def _unconfirmed_rows(self) -> list[dict]:
        """進場單送出後沒收到明確回覆（斷線、逾時、程式剛好重啟）、還不知道有沒有成交的單。"""
        rows = [dict(r) | {"orders": json.loads(r["orders"] or "{}")} for r in self.store._all(
            "SELECT * FROM live_trades WHERE status='ERROR' AND orders LIKE '%\"setup\"%' ORDER BY id")]
        return [r for r in rows if r["orders"].get("setup") and r["orders"].get("cid") and "entry" not in r["orders"]]

    def open_markets(self) -> list[str]:
        """目前有實單部位的市場（收盤時優先掃描用）。"""
        if self.http is None or not self.s.has_trade_keys:
            return []
        return list(dict.fromkeys(r["market"] for r in self._open_rows() if r["env"] == self.env))

    def today_pnl(self) -> float:
        day = tpe_day(self.now_fn())
        return sum((r["pnl_u"] or 0) for r in self.store._all(
            "SELECT pnl_u, closed_at FROM live_trades WHERE status='CLOSED' AND closed_at IS NOT NULL"
            " AND signal_id > 0")
            if tpe_day(r["closed_at"]) == day)

    def today_realized(self) -> float:
        """面板顯示用：今天（台北）已實現淨損益，TP1／手動減倉一成交就計入（orders.booked），
        整筆結束時只再加上「總損益 − 先前已計入的」，不重複算。
        每日虧損上限不看這個數字，仍用 today_pnl()（只算整筆結束的單）。"""
        day, total = tpe_day(self.now_fn()), 0.0
        for r in self.store._all("SELECT status, orders, pnl_u, fee_u, closed_at FROM live_trades"
                                 " WHERE status IN ('OPEN','CLOSED') AND signal_id > 0 AND env=?", (self.env,)):
            booked = (json.loads(r["orders"] or "{}").get("booked") or {}).get("days") or {}
            total += booked.get(str(day), 0.0)
            # pnl_u 與 fee_u 都是 0 ＝ 出場時查不到成交紀錄，只保留先前已計入的部分
            if r["status"] == "CLOSED" and r["closed_at"] and tpe_day(r["closed_at"]) == day and (r["pnl_u"] or r["fee_u"]):
                total += (r["pnl_u"] or 0.0) - sum(booked.values())
        return total

    def skipped_result(self, row: dict) -> dict:
        """跳過的單後來怎麼了（使用者 2026-12-24）：同一訊號的模擬單最後損益（已扣估計成本），
        換算成當時若有下單的名目倉位（止損超過 trade_max_stop_pct 減半）。只供顯示，不進任何損益統計。"""
        if row["status"] != "SKIPPED":
            return {}
        sig = self.store.signal(row["signal_id"])
        if not sig or not sig.get("entry"):
            return {"sim_status": "MISSING"}
        if sig["status"] != "CLOSED":
            part = tp1_realized(sig, self.s.costs)
            if part is None:
                return {"sim_status": "OPEN"}
            size = self._would_size(sig["market"], sig["entry"], sig["stop"], row.get("created_at"))
            return {"sim_status": "OPEN", "sim_tp1_u": part * size, "sim_size_u": size}
        if sig.get("net_r") is None or sig.get("exit_reason") == "INVALID":
            return {"sim_status": "INVALID"}
        size = self._would_size(sig["market"], sig["entry"], sig["stop"], row.get("created_at"))
        dist = abs(sig["entry"] - sig["stop"]) / sig["entry"]
        return {"sim_status": "CLOSED", "sim_u": sig["net_r"] * dist * size, "sim_size_u": size}

    def _would_size(self, market: str, entry: float, stop: float, created_at: int | None = None) -> float:
        """這筆若有下單的名目倉位（U）。依目前設定；主幣改 15000 U 之前的舊紀錄仍用當時的保證金，歷史總盈虧才不會跟著變。"""
        from app.markets import CORE, NO_SIGNAL
        core = market in {m.key for m in CORE} | NO_SIGNAL   # HYPE 的舊紀錄是主幣時期的
        margin = self.s.trade_margin_u if core else self.s.trade_radar_margin_u
        if created_at is not None and created_at < CORE_3000_SINCE:
            margin = min(margin, 2000.0)
        size = margin * self.s.trade_leverage
        if abs(entry - stop) / entry * 100 > self.s.trade_max_stop_pct:
            size *= self.s.trade_far_stop_size
        return size

    def totals(self) -> dict:
        """面板兩個總盈虧（使用者 2026-12-27），範圍＝目前環境的全部下單紀錄。
        算已結束的單，加上進行中但已到 TP1 的那一段（tp1＝筆數；其餘部位等出場才計入，出場後改用整筆結果，不重複算）：
        - all：做到＋跳過＋下單失敗的每一筆，都用同一訊號的模擬單結果；有成交的用實際倉位，其餘用當時若下單的倉位。
        - done：真的成交的單，用幣安實際損益（扣手續費，不含資金費）。查不到成交紀錄的不加總，另計筆數。
        只供顯示，每日虧損上限不看這裡。
        alt_n／alt_u：上面已結束的數字裡，屬於舊規則小幣（紀錄不列在頁面上，但總計照算）的筆數與金額。"""
        from app.markets import alt_record, off_page
        al = {"u": 0.0, "n": 0, "open": 0, "tp1": 0, "alt_n": 0, "alt_u": 0.0}
        done = {"u": 0.0, "n": 0, "open": 0, "tp1": 0, "unknown": 0, "alt_n": 0, "alt_u": 0.0}
        for r in self.store._all(
                "SELECT t.status, t.market, t.created_at, t.qty, t.entry AS fill, t.opened_at, t.pnl_u, t.fee_u, t.orders,"
                " s.status AS sig_status, s.entry, s.stop, s.net_r, s.exit_reason,"
                " s.direction, s.tp1, s.tp1_hit, s.exit_plan, s.params"
                " FROM live_trades t LEFT JOIN signals s ON s.id=t.signal_id WHERE t.env=? AND t.signal_id > 0", (self.env,)):
            prm = json.loads(r["params"] or "{}")
            hidden_alt = alt_record(r["market"], bool(prm.get("radar_paper"))) and off_page(r["market"], prm)
            if r["status"] == "OPEN":
                days = (json.loads(r["orders"] or "{}").get("booked") or {}).get("days")
                if days:     # TP1（或手動減倉）已成交的那一段，幣安實際損益
                    done["u"] += sum(days.values())
                    done["tp1"] += 1
                else:
                    done["open"] += 1
            elif r["status"] == "CLOSED" and (r["pnl_u"] or r["fee_u"]):
                done["u"] += r["pnl_u"] or 0.0
                done["n"] += 1
                if hidden_alt:
                    done["alt_n"] += 1
                    done["alt_u"] += r["pnl_u"] or 0.0
            elif r["status"] == "CLOSED" or (r["status"] == "ERROR" and r["opened_at"]):
                done["unknown"] += 1     # 出場時查不到成交紀錄，或止損掛不上而立刻平倉（沒存損益）
            if not r["entry"]:
                continue
            size = (r["qty"] or 0) * (r["fill"] or 0) or self._would_size(r["market"], r["entry"], r["stop"], r["created_at"])
            if r["sig_status"] != "CLOSED":
                part = tp1_realized(dict(r), self.s.costs)
                if part is None:
                    al["open"] += 1
                else:
                    al["u"] += part * size
                    al["tp1"] += 1
            elif r["net_r"] is not None and r["exit_reason"] != "INVALID":
                pnl = r["net_r"] * abs(r["entry"] - r["stop"]) / r["entry"] * size
                al["u"] += pnl
                al["n"] += 1
                if hidden_alt:
                    al["alt_n"] += 1
                    al["alt_u"] += pnl
        return {"all": al, "done": done}

    async def _book_partial(self, row: dict) -> None:
        """部分平倉（TP1、手動減倉）的已實現淨損益記到成交當天，給面板用；同一個剩餘數量只記一次。
        查不到或紀錄還沒齊就下一輪對帳再試，不影響止損與對帳。"""
        amt, qty = abs(row.get("_amt") or 0.0), row["qty"] or 0.0
        if not amt or amt >= qty * (1 - 1e-6):
            return
        cur = self.store._one("SELECT status, orders FROM live_trades WHERE id=?", (row["id"],))
        if not cur or cur["status"] != "OPEN":
            return
        orders = json.loads(cur["orders"] or "{}")
        booked = orders.get("booked") or {"left": None, "days": {}}
        if booked["left"] == amt:
            return
        try:
            pnl, fee, full, ts = await self._fills(row, qty - amt, tries=1)
        except Exception as e:  # noqa: BLE001
            log.warning("book partial %s: %s", row["symbol"], e)
            return
        if not full:
            return
        days = booked["days"]
        day = str(tpe_day(ts or self.now_fn()))
        days[day] = days.get(day, 0.0) + pnl - fee - sum(days.values())
        orders["booked"] = {"left": amt, "days": days}
        self._update(row["id"], orders=orders)

    @property
    def margin_mode_text(self) -> str:
        return "全倉" if self.s.trade_margin_mode == "cross" else "逐倉"

    def summary(self) -> dict:
        b = self.blocked_reason()
        return {"env": self.env, "enabled": self.s.trade_enabled, "switch": self.store.get_meta("trade_switch") == "on",
                "active": b is None, "blocked": b, "keys": self.s.has_trade_keys,
                "margin_u": self.s.trade_margin_u, "leverage": self.s.trade_leverage,
                "margin_mode": self.margin_mode_text,
                "notional_u": self.s.trade_margin_u * self.s.trade_leverage,
                "max_positions": self.s.trade_max_positions, "daily_loss_u": self.s.trade_daily_loss_u,
                "funding_max": self.s.trade_funding_max,
                "radar_funding_max": self.s.trade_radar_funding_max,
                "radar_1h_funding_max": self.s.trade_radar_1h_funding_max, "min_mtf": self.s.trade_min_mtf,
                "radar_min_mtf": max(RADAR_MIN_MTF, self.s.trade_radar_min_mtf), "radar_short_only": True,
                "skip_adverse": self.s.trade_skip_adverse,
                "max_stop_pct": self.s.trade_max_stop_pct, "far_stop_size": self.s.trade_far_stop_size,
                "hard_stop_pct": self.s.trade_hard_stop_pct,
                "radar": self.s.trade_radar and bool(self.s.trade_radar_strategies),
                "core_strategies": list(self.s.trade_core_strategies),
                "utbot_markets": sorted(UTBOT_MARKETS),
                "five_bar_markets": sorted(FIVE_BAR_MARKETS),
                "radar_strategies": list(self.s.trade_radar_strategies),
                "radar_strategy_names": [STRATEGY_NAMES.get(x, x) for x in self.s.trade_radar_strategies],
                "radar_margin_u": self.s.trade_radar_margin_u,
                "core_weekend_pause": self.s.trade_core_weekend_pause,
                "open": len(self._open_rows()), "today_pnl_u": self.today_realized(),
                "web_toggle": bool(self.s.trade_admin_token)}

    def _insert(self, sig: dict, symbol: str, status: str, reason: str, **kw) -> int:
        cols = {"signal_id": sig["id"], "market": sig["market"], "symbol": symbol, "direction": sig["direction"],
                "env": self.env, "status": status, "reason": reason, "created_at": int(self.now_fn()), **kw}
        if "orders" in cols:
            cols["orders"] = json.dumps(cols["orders"])
        with self.store.lock, self.store.conn:
            cur = self.store.conn.execute(
                f"INSERT OR IGNORE INTO live_trades({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                list(cols.values()))
            return cur.lastrowid

    def _update(self, row_id: int, **kw) -> None:
        if "orders" in kw:
            kw["orders"] = json.dumps(kw["orders"])
        with self.store.lock, self.store.conn:
            self.store.conn.execute(f"UPDATE live_trades SET {','.join(k + '=?' for k in kw)} WHERE id=?",
                                    [*kw.values(), row_id])

    def _seen(self, signal_id: int) -> bool:
        return self.store._one("SELECT 1 FROM live_trades WHERE signal_id=?", (signal_id,)) is not None

    def _say(self, text: str) -> None:
        if self.notify is not None:
            try:
                self.notify(text)
            except Exception:  # noqa: BLE001
                log.exception("trade notify")

    # ---------------------------------------------------------- market data
    async def _funding(self, symbol: str) -> dict | None:
        if self.public is None:
            return None
        now = self.now_fn()
        if now - self._ivs_at > 3600:
            try:
                d = await self.public("/fapi/v1/fundingInfo", None)
                self._ivs = {x["symbol"]: int(x["fundingIntervalHours"]) for x in d
                             if isinstance(x, dict) and x.get("fundingIntervalHours")}
                self._ivs_at = now
            except Exception as e:  # noqa: BLE001
                log.warning("fundingInfo: %s", e)
        p = await self.public("/fapi/v1/premiumIndex", {"symbol": symbol})
        rate = float(p.get("lastFundingRate") or 0)
        iv = self._ivs.get(symbol, 8)
        return {"rate": rate, "interval_h": iv, "rate_8h": rate * 8 / iv}

    async def _symbol_info(self, symbol: str) -> dict:
        if not self._info or self.now_fn() - self._info_at > 6 * 3600:
            d = await (self.http("GET", "/fapi/v1/exchangeInfo", None, signed=False) if self.http is not None
                       else self.public("/fapi/v1/exchangeInfo", None))   # 沒設金鑰時，小幣條件檢查仍要看價格精度
            info = {}
            for s in d.get("symbols", []):
                f = {x["filterType"]: x for x in s.get("filters", [])}
                lot = f.get("LOT_SIZE", {})
                mlot = f.get("MARKET_LOT_SIZE", lot)
                step = mlot.get("stepSize") or lot.get("stepSize") or "0.001"
                if float(step) <= 0:
                    step = lot.get("stepSize") or "0.001"
                info[s["symbol"]] = {"step": step,
                                     "tick": f.get("PRICE_FILTER", {}).get("tickSize", "0.01"),
                                     "min_notional": float(f.get("MIN_NOTIONAL", {}).get("notional", 5)),
                                     "min_qty": max(float(mlot.get("minQty") or 0), float(lot.get("minQty") or 0)),
                                     "max_qty": float(mlot.get("maxQty") or 0) or float(lot.get("maxQty") or 0) or None,
                                     "status": s.get("status"),
                                     "contract": s.get("contractType", "PERPETUAL"),
                                     "quote": s.get("quoteAsset", "USDT")}
            self._info, self._info_at = info, self.now_fn()
        if symbol not in self._info:
            raise BinanceError(f"{symbol} 在{'測試網' if self.env == 'testnet' else '交易所'}沒有這個合約")
        return self._info[symbol]

    async def _tradable(self, symbol: str) -> str | None:
        """合約有上市、正在交易、是 USDT 永續 → None；否則回傳跳過原因（雷達小幣常見）。"""
        try:
            info = await self._symbol_info(symbol)
        except BinanceError as e:
            if "沒有這個合約" in str(e):
                return f"幣安合約沒有 {symbol}"
            raise
        if info.get("status") != "TRADING":
            return f"{symbol} 合約目前不能交易（狀態 {info.get('status')}）"
        if info.get("contract") != "PERPETUAL" or info.get("quote") != "USDT":
            return f"{symbol} 不是 USDT 永續合約"
        return None

    async def _position_amt(self, symbol: str, ps: str | None = None) -> float:
        """部位數量（多正空負）。ps＝雙向持倉的 LONG／SHORT 只看那一邊；None 或 BOTH 看全部。"""
        d = await self.http("GET", "/fapi/v3/positionRisk", {"symbol": symbol})
        return sum(float(x.get("positionAmt") or 0) for x in (d or []) if x.get("symbol") == symbol
                   and (ps in (None, "BOTH") or x.get("positionSide") == ps))

    # ---------------------------------------------------------- 浮動損益（只給網頁顯示，不影響下單與對帳）
    async def _available(self) -> float | None:
        """可用保證金（U），只用在提醒文字；查不到回 None。"""
        try:
            return float((await self.http("GET", "/fapi/v3/account", {}))["availableBalance"])
        except Exception as e:  # noqa: BLE001
            log.warning("available balance: %s", e)
            return None

    async def _positions(self) -> list[dict] | None:
        """帳戶全部部位，5 秒內共用（多個瀏覽器同時開也只問一次）；問不到回 None，30 秒後再試。"""
        async with self._pos_lock:
            now = time.monotonic()
            if now >= self._pos_until:
                try:
                    self._pos = await asyncio.wait_for(self.http("GET", "/fapi/v3/positionRisk", {}), 6) or []
                    self._pos_until = time.monotonic() + 5
                except Exception as e:  # noqa: BLE001
                    log.info("live positions: %s", e)
                    self._pos, self._pos_until = None, time.monotonic() + 30
            return self._pos

    async def _realized_part(self, row: dict, left: float) -> float | None:
        """這筆單到目前的已實現盈虧（已平倉損益＋手續費＋資金費），和幣安 App 持倉卡的「已實現盈虧」同口徑。
        剩餘數量沒變就 60 秒內用快取。"""
        hit, now = self._realized.get(row["id"]), time.monotonic()
        if hit and hit[0] == left and now < hit[2]:
            return hit[1]
        try:
            start = int((row["opened_at"] or row["created_at"]) * 1000) - 60_000
            inc = await asyncio.wait_for(self.http("GET", "/fapi/v1/income", {
                "symbol": row["symbol"], "startTime": start, "limit": 1000}), 6)
            v = sum(float(x.get("income") or 0) for x in inc or [] if x.get("asset", "USDT") == "USDT"
                    and x.get("incomeType") in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE"))
        except Exception as e:  # noqa: BLE001
            log.info("live realized %s: %s", row["symbol"], e)
            v = hit[1] if hit else None
        self._realized[row["id"]] = (left, v, now + 60)
        return v

    async def floats(self, prices: dict[str, float] | None = None) -> dict[int, dict]:
        """持倉中實單的浮動損益：直接用幣安部位的開倉均價、數量、標記價與未實現盈虧，數字和幣安 App 一致；
        收益率＝未實現盈虧 ÷ 起始保證金（標記價名目 ÷ 槓桿），也和 App 同算法。
        部位問不到時退回用紀錄的數量、均價與 prices（幣安最新價）估算。"""
        rows = [r for r in self._open_rows() if r["env"] == self.env]
        if not rows:
            return {}
        pos = await self._positions() if self.http is not None else None
        out = {}
        for r in rows:
            qty, sgn = r["qty"] or 0.0, 1 if r["direction"] == "LONG" else -1
            entry, upnl, margin = r["entry"], None, None
            if pos is None:
                left = r["orders"].get("manual_left") or (qty - (r["tp1_qty"] or 0) if r["be_moved"] else qty)
                price = (prices or {}).get(r["symbol"])
            else:
                ps = r["orders"].get("ps", "BOTH")
                x = next((x for x in pos if x.get("symbol") == r["symbol"]
                          and (ps == "BOTH" or x.get("positionSide") == ps)
                          and sgn * float(x.get("positionAmt") or 0) > 0), {})
                left = abs(float(x.get("positionAmt") or 0))
                price = float(x.get("markPrice") or 0) or None
                entry = float(x.get("entryPrice") or 0) or entry
                upnl = float(x["unRealizedProfit"]) if x.get("unRealizedProfit") not in (None, "") else None
                margin = float(x.get("positionInitialMargin") or 0) or None
            f = {"entry": entry, "price": price, "left": left, "float_u": None, "float_pct": None, "realized_u": None}
            if left > 0 and price and entry:
                f["float_u"] = upnl if upnl is not None else (price - entry) * sgn * left
                f["float_pct"] = f["float_u"] / (margin or left * price / self.s.trade_leverage)
            if self.http is not None:
                f["realized_u"] = await self._realized_part(r, left)
            out[r["id"]] = f
        return out

    async def _external(self, symbol: str) -> str | None:
        """交易所上這個幣已有部位或掛單（不是機器人開的，例如手動單）→ 回傳原因；乾淨回傳 None。
        機器人絕不和手動單合併、反手或動到它的掛單（使用者 2026-12-19：手動跟了 HYPE、ZEC 空單）。"""
        d = await self.http("GET", "/fapi/v3/positionRisk", {"symbol": symbol})
        if any(float(x.get("positionAmt") or 0) != 0 for x in (d or []) if x.get("symbol") == symbol):
            return "交易所上這個幣已有部位（手動單或其他），機器人不碰"
        n = len(await self.http("GET", "/fapi/v1/openOrders", {"symbol": symbol}) or [])
        try:
            a = await self.http("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol})
            n += len(a.get("orders", a) if isinstance(a, dict) else a or [])
        except BinanceError as e:
            if e.status != 404:
                raise
        if n:
            return f"交易所上這個幣已有 {n} 張掛單（手動單或其他），機器人不碰"
        return None

    # ---------------------------------------------------------- orders
    async def _cond(self, symbol: str, side: str, typ: str, trigger: str, qty: str | None, ps: str = "BOTH") -> dict:
        """條件單（止損／止盈）。幣安 2025-12 起改走 Algo Order API；找不到該 API（404）才退回舊的下單端點。
        ps：單向持倉 BOTH；雙向持倉傳 LONG／SHORT（雙向不能帶 reduceOnly）。"""
        p = {"algoType": "CONDITIONAL", "symbol": symbol, "side": side, "type": typ, "triggerPrice": trigger,
             "workingType": "CONTRACT_PRICE", "priceProtect": "true"}
        if ps != "BOTH":
            p["positionSide"] = ps
        if qty is None:
            p["closePosition"] = "true"
        else:
            p["quantity"] = qty
            if ps == "BOTH":
                p["reduceOnly"] = "true"
        try:
            r = await self.http("POST", "/fapi/v1/algoOrder", p)
            return {"kind": "algo", "id": r.get("algoId")}
        except BinanceError as e:
            if e.status != 404:
                raise
        p.pop("algoType")
        p["stopPrice"] = p.pop("triggerPrice")
        r = await self.http("POST", "/fapi/v1/order", p)
        return {"kind": "std", "id": r.get("orderId")}

    async def _cancel(self, symbol: str, o: dict | None) -> None:
        if not o or o.get("id") is None:
            return
        try:
            if o.get("kind") == "algo":
                await self.http("DELETE", "/fapi/v1/algoOrder", {"symbol": symbol, "algoId": o["id"]})
            else:
                await self.http("DELETE", "/fapi/v1/order", {"symbol": symbol, "orderId": o["id"]})
        except BinanceError as e:
            log.info("cancel %s %s: %s", symbol, o, e)   # 已成交或已撤銷

    async def _live_ids(self, symbol: str) -> set | None:
        """這個幣目前還掛著的單：{("algo", id), ("std", id)}。查詢失敗回傳 None（這輪就不判斷單子是否被撤）。"""
        try:
            out = {("std", str(o.get("orderId"))) for o in await self.http("GET", "/fapi/v1/openOrders", {"symbol": symbol}) or []}
            try:
                a = await self.http("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol})
                for o in (a.get("orders", []) if isinstance(a, dict) else a or []):
                    out.add(("algo", str(o.get("algoId"))))
            except BinanceError as e:
                if e.status != 404:
                    raise
            return out
        except BinanceError as e:
            log.warning("open orders %s: %s", symbol, e)
            return None

    async def _cancel_own(self, symbol: str, orders: dict) -> None:
        """只撤機器人自己掛的單（止損、TP1、TP3），不動同一個幣的其他掛單。"""
        for k in ("sl", "tp1", "tp3"):
            await self._cancel(symbol, orders.get(k))

    async def _market_close(self, symbol: str, amt: float, step: str, ps: str = "BOTH",
                            cap: float | None = None) -> None:
        """市價平掉 amt（多正空負）；cap＝最多平多少（機器人自己的數量），不會多平到別人的部位。"""
        q = abs(amt) if cap is None else min(abs(amt), abs(cap))
        if q <= 0:
            return
        p = {"symbol": symbol, "side": "SELL" if amt > 0 else "BUY", "type": "MARKET", "quantity": fmt_qty(q, step)}
        if ps == "BOTH":
            p["reduceOnly"] = "true"
        else:
            p["positionSide"] = ps
        await self.http("POST", "/fapi/v1/order", p)

    # ---------------------------------------------------------- entry
    def __call__(self, sig: dict | None, ctx: dict) -> None:
        """引擎在送出開單通知的同一時間呼叫（同步）；實際下單在背景任務裡。"""
        if not sig or sig.get("mode") != "live" or not (sig.get("params") or {}).get("paper"):
            return
        if self._seen(sig["id"]):
            return
        market = ctx.get("market")
        try:
            asyncio.get_event_loop().create_task(self.execute(sig, market))
        except RuntimeError:
            log.warning("no event loop for trade %s", sig["id"])

    def _radar_filters(self, sig: dict, funding: dict | None) -> str | None:
        """雷達小幣的共振 4/4、共振不利、資金流、資金費率、止損上限。"""
        return check_filters(sig, funding, self.s, max(RADAR_MIN_MTF, self.s.trade_radar_min_mtf), skip_adverse=True,
                             funding_max=self.s.trade_radar_funding_max, hourly_max=self.s.trade_radar_1h_funding_max)

    async def radar_gate(self, sig: dict, symbol: str) -> tuple[str | None, bool]:
        """雷達小幣要不要出訊號（v0.4.165）：回傳（不通過的原因或 None, 是否可稍後再試）。
        條件和下實單相同，所以訊號、模擬單、通知、實單是同一批單；不看下單開關、同時持倉與每日虧損上限。"""
        why = radar_rule_reason(sig)
        if why:
            return why, False
        p = sig.get("params") or {}
        if (p.get("mtf") or {}).get("n") is None or not (p.get("cvd") or {}).get("word"):
            return "還沒有共振或資金流資料", True
        try:
            why = await self._tradable(symbol)
            if why:
                return why, False
            tick = float((await self._symbol_info(symbol))["tick"] or 0)
            funding = await self._funding(symbol)
        except Exception as e:  # noqa: BLE001
            return f"合約規格或資金費率查詢失敗：{e}", True
        if tick <= 0 or tick / sig["entry"] * 100 > self.s.trade_max_tick_pct:
            return f"價格最小跳動 {tick:g} 占進場價超過 {self.s.trade_max_tick_pct:g}%，精度太粗", False
        return self._radar_filters(sig, funding), False

    async def execute(self, sig: dict, market) -> int | None:
        async with self._lock:
            return await self._execute(sig, market)

    async def _execute(self, sig: dict, market) -> int | None:
        if self._seen(sig["id"]):
            return None
        symbol = (getattr(market, "symbols", None) or {}).get("binance") or f"{sig['market']}USDT"
        from app.markets import CORE
        kind = getattr(market, "kind", None) or "core"
        if kind == "core":
            if sig["market"] not in {m.key for m in CORE if m.kind == "core"}:
                return None
            # 使用者 2026-12-21：主幣只下 MACD 柱背離（TRADE_CORE_STRATEGIES）；其他策略不下、也不記一列
            # 2026-12-31：NEAR、ETH、AAVE 另外下 UT Bot 快慢線；同一個幣已有實單就跳過（和回測「兩個一起跑」相同）
            # 2027-01-02：LINK、ETH 另外下五柱共振，規則同上
            if not core_trades(sig.get("strategy"), sig["market"], self.s.trade_core_strategies):
                return None
        elif kind == "radar":
            # 使用者 2026-12-21：雷達小幣也下，但只下指定策略（TRADE_RADAR_STRATEGIES）：Vegas＋量能出場；
            # 2026-12-28 加入 F 單邊趨勢延續，下單條件與倉位沿用小幣規則；2026-12-31 小幣策略全部停用（名單為空）
            # v0.4.165：恢復，只做 Vegas＋量能、只做空（寫死，舊的 .env 蓋不掉）
            if not self.s.trade_radar or sig.get("strategy") not in self.s.trade_radar_strategies or radar_rule_reason(sig):
                return None   # 不下、也不記一列
        else:
            return None       # 自選幣、只看圖表、已移除的幣都不下
        b = self.blocked_reason()
        if b is not None:
            # 開關沒開時不記錄（避免每筆訊號都塞一列）；只記「開著但被條件擋下」的
            return None
        skip = None
        if kind == "core" and self.s.trade_core_weekend_pause and weekend_pause(self.now_fn()):
            skip = WEEKEND_TEXT
        if skip is None:
            try:
                skip = await self._tradable(symbol)
            except Exception as e:  # noqa: BLE001
                skip = f"合約規格查詢失敗：{e}"
        funding = None
        if skip is None:
            try:
                funding = await self._funding(symbol)
            except Exception as e:  # noqa: BLE001
                skip = f"資金費率查詢失敗：{e}"
        skip = skip or (self._radar_filters(sig, funding) if kind == "radar" else check_filters(
            sig, funding, self.s, self.s.trade_min_mtf, skip_adverse=self.s.trade_skip_adverse,
            funding_max=self.s.trade_funding_max))
        opens = self._open_rows() + self._unconfirmed_rows()
        if skip is None and len(opens) >= self.s.trade_max_positions:
            skip = f"同時持倉已達上限 {self.s.trade_max_positions} 筆"
        if skip is None and any(r["symbol"] == symbol for r in opens):
            skip = "這個幣已經有實單部位"
        if skip is None and self.today_pnl() <= -abs(self.s.trade_daily_loss_u):
            skip = f"今天已實現虧損達上限 {self.s.trade_daily_loss_u:,.0f} U"
        if skip:
            rid = self._insert(sig, symbol, "SKIPPED", skip)
            self._say(f"⏭ 實單跳過｜{sig['market']}{_tag(sig)} {'做多' if sig['direction'] == 'LONG' else '做空'}：{skip}")
            return rid
        margin = self.s.trade_radar_margin_u if kind == "radar" else self.s.trade_margin_u
        return await self._open(sig, symbol, margin)

    async def _open(self, sig: dict, symbol: str, margin: float | None = None) -> int | None:
        margin = self.s.trade_margin_u if margin is None else margin
        d = sig["direction"]
        side, exit_side = ("BUY", "SELL") if d == "LONG" else ("SELL", "BUY")
        rid = self._insert(sig, symbol, "ERROR", "下單中", stop=sig["stop"], tp1=sig["tp1"], tp3=sig.get("tp3"))
        orders: dict[str, Any] = {}
        step = "0.001"
        try:
            dual = await self.http("GET", "/fapi/v1/positionSide/dual", {})
            ps = d if (dual or {}).get("dualSidePosition") else "BOTH"   # 單向、雙向持倉都支援
            orders["ps"] = ps
            info = await self._symbol_info(symbol)
            step, tick = info["step"], info["tick"]
            ext = await self._external(symbol)
            if ext:
                self._update(rid, status="SKIPPED", reason=ext, orders=orders)
                self._say(f"⏭ 實單跳過｜{sig['market']} {'做多' if d == 'LONG' else '做空'}：{ext}")
                return rid
            try:
                await self.http("POST", "/fapi/v1/marginType", {
                    "symbol": symbol, "marginType": "CROSSED" if self.s.trade_margin_mode == "cross" else "ISOLATED"})
            except BinanceError as e:
                if e.code != -4046:   # -4046 = 已經是這個模式
                    raise
            try:
                await self.http("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": int(self.s.trade_leverage)})
            except BinanceError as e:
                raise SkipTrade(f"設定 {self.s.trade_leverage:g} 倍槓桿失敗：{e}") from e
            mark = float((await self.http("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False))["markPrice"])
            # 下單前再確認止損／TP1 還在正確的一邊（價格已越過就不追）
            sgn = 1 if d == "LONG" else -1
            if (sig["stop"] - mark) * sgn >= 0 or (sig["tp1"] - mark) * sgn <= 0:
                self._update(rid, status="SKIPPED", reason="現價已越過止損或 TP1，不追單")
                return rid
            sl_now = abs(mark - sig["stop"]) / mark * 100
            if sl_now > self.s.trade_hard_stop_pct:
                self._update(rid, status="SKIPPED",
                             reason=f"以現價算止損 {sl_now:.1f}% 超過 {self.s.trade_hard_stop_pct:g}%，不下單")
                return rid
            sl_sig = abs(sig["entry"] - sig["stop"]) / sig["entry"] * 100 if sig.get("entry") else 0.0
            sl_far = max(sl_now, sl_sig)
            half = sl_far > self.s.trade_max_stop_pct
            if half:   # 使用者 2026-12-21：止損超過上限照做，保證金砍半（主幣、小幣都一樣）
                margin = margin * self.s.trade_far_stop_size
            self._check_spec(sig, info, mark)
            notional = margin * self.s.trade_leverage
            qty = floor_step(notional / mark, step)
            if qty <= 0 or qty < info.get("min_qty", 0) or qty * mark < info["min_notional"]:
                raise SkipTrade(f"數量 {fmt_qty(qty, step)} 低於幣安最小下單量／金額")
            if info.get("max_qty") and qty > info["max_qty"]:
                raise SkipTrade(f"數量 {fmt_qty(qty, step)} 超過幣安市價單上限 {info['max_qty']:g}")
            frac0 = tp1_fraction(sig.get("exit_plan"))
            if frac0 < 1:
                q1 = floor_step(qty * frac0, step)
                if q1 < max(info.get("min_qty", 0), float(step)) or (qty - q1) < info.get("min_qty", 0):
                    raise SkipTrade("數量太小，TP1 分批出場無法符合最小下單量")
            # 送單前先存檔：回覆逾時或程式剛好重啟時，對帳才知道有這張單要確認（v0.4.157）。
            # setup＝止損／止盈還沒全部掛好；全部掛好才拿掉
            orders["cid"] = f"bot{rid}x{int(self.now_fn() * 1000)}"
            orders["setup"] = {"frac": frac0, "tp3": bool(sig.get("exit_plan") == "half_tp1_be_tp3" and sig.get("tp3")),
                               "sent": int(self.now_fn())}
            self._update(rid, orders=orders)
            try:
                r = await self.http("POST", "/fapi/v1/order", {"symbol": symbol, "side": side, "type": "MARKET",
                                                               "quantity": fmt_qty(qty, step), "newOrderRespType": "RESULT",
                                                               "newClientOrderId": orders["cid"],
                                                               **({} if ps == "BOTH" else {"positionSide": ps})})
                unknown = "幣安還在處理" if r.get("status") in ("NEW", "PARTIALLY_FILLED") else None
            except BinanceError as e:
                if not outcome_unknown(e) and e.code not in NO_MARGIN:
                    orders.pop("setup", None)   # 幣安明確拒絕，沒有這張單
                    raise
                r, unknown = None, str(e) if outcome_unknown(e) else None
            if unknown:
                r = await self._confirm_entry(symbol, orders["cid"])
                if r is None:
                    self._update(rid, reason=f"進場單沒收到幣安明確回覆，確認中（{unknown}）")
                    self._say(f"⚠️ 實單進場待確認｜{sig['market']} {'做多' if d == 'LONG' else '做空'}：沒收到幣安明確回覆，不確定有沒有成交。\n"
                              "約每 10 秒查一次，查到成交就補掛止損；在那之前請到幣安 App 看有沒有持倉")
                    return rid
            if r is None:
                orders.pop("setup", None)
                # 使用者 2026-12-28：保證金不夠要用 Telegram 清楚提醒；不縮小倉位、不重試
                free = await self._available()
                need = f"需要約 {margin:,.0f} U" + (f"，可用 {free:,.0f} U" if free is not None else "")
                self._update(rid, status="SKIPPED", reason=f"保證金不足，這筆沒開（{need}）", orders=orders)
                self._say(f"💰 保證金不足，這筆沒開｜{sig['market']} {'做多' if d == 'LONG' else '做空'}\n"
                          f"{need}\n"
                          f"現價 {mark:g}｜止損 {round_tick(sig['stop'], tick)}｜TP1 {round_tick(sig['tp1'], tick)}\n"
                          "不會自動補單；已開的單不受影響")
                return rid
            filled = float(r.get("executedQty") or 0)
            avg = float(r.get("avgPrice") or 0) or mark
            orders["entry"] = {"kind": "std", "id": r.get("orderId")}
            if filled <= 0:
                orders.pop("setup", None)
                raise BinanceError("市價單沒有成交")
            self._update(rid, status="OPEN", reason="已進場", qty=filled, entry=avg, opened_at=int(self.now_fn()),
                         orders=orders)
            try:
                orders["sl"] = await self._cond(symbol, exit_side, "STOP_MARKET", round_tick(sig["stop"], tick), None, ps)
            except BinanceError as e:
                # 止損掛不上 → 立刻平倉，不留裸單
                await self._market_close(symbol, filled if d == "LONG" else -filled, step, ps)
                if outcome_unknown(e):   # 回覆逾時但其實有掛上 → 部位已平，撤掉它
                    await self._drop_orphan_stop(symbol, exit_side, round_tick(sig["stop"], tick), ps)
                orders.pop("setup", None)
                self._update(rid, status="ERROR", reason=f"止損掛單失敗，已市價平倉：{e}", closed_at=int(self.now_fn()),
                             orders=orders)
                self._say(f"⚠️ 實單錯誤｜{sig['market']}：止損掛單失敗，已市價平倉（{e}）\n"
                          + await self._part_pnl({"symbol": symbol, "direction": d, "orders": orders, "qty": filled,
                                                  "entry": avg, "opened_at": int(self.now_fn())}, 0.0))
                return rid
            frac = tp1_fraction(sig.get("exit_plan"))
            tp1_qty = floor_step(filled * frac, step) if frac < 1 else filled
            if frac >= 1 or tp1_qty >= filled:
                orders["tp1"] = await self._cond(symbol, exit_side, "TAKE_PROFIT_MARKET", round_tick(sig["tp1"], tick), None, ps)
            elif tp1_qty > 0:
                orders["tp1"] = await self._cond(symbol, exit_side, "TAKE_PROFIT_MARKET", round_tick(sig["tp1"], tick),
                                                 fmt_qty(tp1_qty, step), ps)
            if sig.get("exit_plan") == "half_tp1_be_tp3" and sig.get("tp3"):
                orders["tp3"] = await self._cond(symbol, exit_side, "TAKE_PROFIT_MARKET", round_tick(sig["tp3"], tick), None, ps)
            orders.pop("setup", None)
            self._update(rid, reason="已進場，止損／止盈已掛" + (f"（止損 {sl_far:.1f}% 超過 {self.s.trade_max_stop_pct:g}%，保證金減半）" if half else ""),
                         tp1_qty=tp1_qty, orders=orders)
            self._say(f"✅ 實單進場（{'測試網' if self.env == 'testnet' else '正式盤'}）｜{sig['market']}{_tag(sig)} "
                      f"{'做多' if d == 'LONG' else '做空'} {fmt_num(filled)} @ {avg:g}\n"
                      f"止損 {round_tick(sig['stop'], tick)}｜TP1 {round_tick(sig['tp1'], tick)}（出 {frac:.0%}）"
                      + (f"｜TP3 {round_tick(sig['tp3'], tick)}" if "tp3" in orders else "")
                      + f"\n保證金 {margin:,.0f} U × {self.s.trade_leverage:g} 倍（{self.margin_mode_text}）"
                      + (f"｜止損 {sl_far:.1f}% 超過 {self.s.trade_max_stop_pct:g}%，倉位減半" if half else ""))
            return rid
        except SkipTrade as e:
            self._update(rid, status="SKIPPED", reason=str(e), orders=orders)
            self._say(f"⏭ 實單跳過｜{sig['market']} {'做多' if d == 'LONG' else '做空'}：{e}")
            return rid
        except Exception as e:  # noqa: BLE001
            row = self.store._one("SELECT status FROM live_trades WHERE id=?", (rid,))
            if row and row["status"] == "OPEN":
                # 已進場但後面的步驟失敗：保留部位，orders.setup 還在 → 對帳每 10 秒補掛缺的單
                miss = "止盈掛單失敗" if orders.get("sl") else "止損掛單失敗，目前沒有止損"
                self._update(rid, reason=f"已進場，但{miss}，會自動重試：{e}", orders=orders)
                self._say(f"⚠️ 實單錯誤｜{sig['market']}：已進場，但{miss}（{e}）。\n"
                          "約每 10 秒自動重試一次，補上後會再通知")
                log.warning("trade %s setup incomplete: %s", sig["id"], e)
                return rid
            # orders.setup 還在＝進場單已送出但出了意料外的錯 → 對帳會去確認有沒有成交
            self._update(rid, status="ERROR", reason=f"下單失敗：{e}", orders=orders)
            self._say(f"⚠️ 實單錯誤｜{sig['market']}：{e}")
            log.warning("trade %s failed: %s", sig["id"], e)
            return rid

    def _check_spec(self, sig: dict, info: dict, mark: float) -> None:
        """價格精度：對齊 tickSize 後，止損／TP 仍在現價正確的一邊、彼此不重疊，且 tick 不會粗到失真。"""
        tick = float(info["tick"] or 0)
        if tick <= 0:
            raise SkipTrade("幣安沒有給價格精度（tickSize）")
        if tick / mark * 100 > self.s.trade_max_tick_pct:
            raise SkipTrade(f"價格最小跳動 {info['tick']} 占現價 {tick / mark * 100:.2f}%，精度太粗")
        sgn = 1 if sig["direction"] == "LONG" else -1
        sl = float(round_tick(sig["stop"], info["tick"]))
        tps = [float(round_tick(sig[k], info["tick"])) for k in ("tp1", "tp3") if sig.get(k)]
        if (sl - mark) * sgn >= 0 or any((tp - mark) * sgn <= 0 for tp in tps) or sl in tps:
            raise SkipTrade("止損／止盈價對齊價格精度後落在現價錯的一邊，無法掛單")

    # ---------------------------------------------------------- 進場不完整時的補救（使用者 2026-12-29）
    async def _query_entry(self, symbol: str, cid: str) -> dict | None:
        """用自訂編號查進場單。回傳最終結果；{} ＝幣安沒有這張單；None ＝還沒有最終結果。"""
        try:
            o = await self.http("GET", "/fapi/v1/order", {"symbol": symbol, "origClientOrderId": cid})
        except BinanceError as e:
            if e.code == -2013:
                return {}
            raise
        return o if o.get("status") in ("FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED") else None

    async def _confirm_entry(self, symbol: str, cid: str) -> dict | None:
        """進場單回覆逾時 → 馬上查兩次；查不到明確結果回 None，交給對帳繼續查。"""
        for i in range(2):
            if i:
                await asyncio.sleep(FILL_RETRY_S)
            try:
                o = await self._query_entry(symbol, cid)
            except BinanceError as e:
                log.warning("confirm entry %s: %s", cid, e)
                continue
            if o:
                return o
        return None

    async def _resolve_entry(self, row: dict) -> bool:
        """對帳時確認進場單有沒有成交：有 → 轉成持倉（回 True，接著補掛止損）；確定沒有 → 結案。"""
        orders = row["orders"]
        o = await self._query_entry(row["symbol"], orders["cid"])
        if o is None or (o == {} and self.now_fn() - orders["setup"].get("sent", 0) < ENTRY_LOST_AFTER_S):
            return False
        filled = float(o.get("executedQty") or 0)
        if filled <= 0:
            orders.pop("setup", None)
            self._update(row["id"], reason="進場單沒收到幣安回覆；已確認沒有成交", orders=orders)
            self._say(f"ℹ️ 實單進場已確認｜{row['market']}：沒有成交，不會補單")
            return False
        orders["entry"] = {"kind": "std", "id": o.get("orderId")}
        self._update(row["id"], status="OPEN", reason="已確認成交，正在補掛止損", qty=filled,
                     entry=float(o.get("avgPrice") or 0) or float(o.get("cumQuote") or 0) / filled or None, opened_at=orders["setup"].get("sent") or int(self.now_fn()),
                     orders=orders)
        return True

    async def _find_cond(self, symbol: str, side: str, typ: str, trigger: str, ps: str) -> dict | None:
        """幣安上是否已有一張相同的條件單（回覆逾時但其實有掛上）→ 沿用，避免重複掛。"""
        def same(o: dict, price: str) -> bool:
            return (o.get("orderType") or o.get("type")) == typ and o.get("side") == side \
                and (o.get("positionSide") or "BOTH") == ps and float(o.get(price) or 0) == float(trigger)
        try:
            a = await self.http("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol})
            for o in (a.get("orders", []) if isinstance(a, dict) else a or []):
                if same(o, "triggerPrice"):
                    return {"kind": "algo", "id": o.get("algoId")}
        except BinanceError as e:
            if e.status != 404:
                raise
        for o in await self.http("GET", "/fapi/v1/openOrders", {"symbol": symbol}) or []:
            if same(o, "stopPrice"):
                return {"kind": "std", "id": o.get("orderId")}
        return None

    async def _drop_orphan_stop(self, symbol: str, side: str, trigger: str, ps: str) -> None:
        try:
            await self._cancel(symbol, await self._find_cond(symbol, side, "STOP_MARKET", trigger, ps))
        except BinanceError as e:
            log.warning("orphan stop %s: %s", symbol, e)

    async def _finish_setup(self, row: dict, sig: dict, info: dict, amt: float, ps: str) -> None:
        """進場後沒掛齊的止損／止盈在這裡補掛（先止損、後止盈）；失敗就丟出例外，下一輪再試。"""
        symbol, orders, setup, tick = row["symbol"], row["orders"], row["orders"]["setup"], info["tick"]
        side = "SELL" if amt > 0 else "BUY"

        async def put(key: str, typ: str, price: float, qty: str | None) -> None:
            t = round_tick(price, tick)
            orders[key] = await self._find_cond(symbol, side, typ, t, ps) or await self._cond(symbol, side, typ, t, qty, ps)
            self._update(row["id"], orders=orders)

        async def close(note: str) -> None:
            await self._cancel_own(symbol, orders)
            await self._market_close(symbol, amt, info["step"], ps, cap=row["qty"])
            await self._drop_orphan_stop(symbol, side, round_tick(row["stop"], tick), ps)
            orders.pop("setup", None)
            self._update(row["id"], orders=orders)
            await self._finish(row, sig, info, note=note)

        fixed_sl = False
        if not orders.get("sl"):
            sl = round_tick(row["stop"], tick)
            orders["sl"] = await self._find_cond(symbol, side, "STOP_MARKET", sl, ps)   # 查詢失敗 → 下一輪再試，不平倉
            try:
                orders["sl"] = orders["sl"] or await self._cond(symbol, side, "STOP_MARKET", sl, None, ps)
                self._update(row["id"], orders=orders)
                fixed_sl = True
            except BinanceError as e:
                if e.code != STOP_EXISTS:   # -4130：幣安上已有另一張全部平倉止損 → 部位有保護，往下補止盈
                    await close(f"補掛止損失敗或價格已越過止損，市價平倉（{e}）")
                    return
        if fixed_sl:
            self._update(row["id"], reason="止損已補掛")
            self._say(f"🛡 實單止損已補掛｜{row['market']} {'做多' if amt > 0 else '做空'} {fmt_num(abs(amt))}："
                      f"止損 {round_tick(row['stop'], tick)}")
        qty, frac = row["qty"] or 0, setup.get("frac", 1)
        part = floor_step(qty * frac, info["step"]) if frac < 1 else qty
        whole = part >= qty
        reduced = abs(amt) < qty - float(info["step"]) / 2
        if not orders.get("tp1") and part > 0 and not reduced:   # 已變少＝TP1 其實成交了，下一輪移保本
            try:
                await put("tp1", "TAKE_PROFIT_MARKET", row["tp1"], None if whole else fmt_qty(part, info["step"]))
            except BinanceError as e:
                if e.code != -2021:
                    raise
                if whole:
                    await close("補掛止盈時價格已到 TP1，市價平倉")
                    return
                # 價格已到 TP1 → 直接市價出 TP1 的比例，下一輪對帳會把止損移到保本
                await self._market_close(symbol, part if amt > 0 else -part, info["step"], ps)
        if setup.get("tp3") and row["tp3"] and not orders.get("tp3"):
            try:
                await put("tp3", "TAKE_PROFIT_MARKET", row["tp3"], None)
            except BinanceError as e:
                if e.code != -2021:
                    raise
                await close("補掛止盈時價格已到 TP3，市價平倉")
                return
        orders.pop("setup", None)
        self._update(row["id"], orders=orders, tp1_qty=part, reason="已進場，止損／止盈已補掛")

    # ---------------------------------------------------------- reconcile
    async def reconcile(self) -> None:
        """對帳（開關關掉也照做，已有的部位要繼續照規則管理）。沒有持倉就不會呼叫幣安。"""
        if self.http is None or not self.s.has_trade_keys:
            return
        async with self._lock:
            for row in self._unconfirmed_rows():
                try:
                    await self._resolve_entry(row)
                except Exception as e:  # noqa: BLE001
                    log.warning("resolve entry %s: %s", row["id"], e)
            for row in self._open_rows():
                try:
                    await self._reconcile_one(row)
                    await self._book_partial(row)
                    self._recon_fail.pop(row["id"], None)
                except Exception as e:  # noqa: BLE001
                    log.warning("reconcile %s: %s", row["id"], e)
                    n = self._recon_fail[row["id"]] = self._recon_fail.get(row["id"], 0) + 1
                    if n == RECON_ALERT_AFTER:   # 連續失敗只提醒一次，恢復後才會再提醒
                        self._say(f"⚠️ 實單對帳連續失敗｜{row['market']}：止損可能沒有跟著移動，請到幣安 App 確認（{e}）")

    async def watch_positions(self) -> bool:
        """輕量檢查：一次請求看全部部位，持倉單的數量和上次不同（TP1／止損成交、手動減倉）就立刻對帳。
        沒有持倉就不呼叫幣安。回傳這次有沒有對帳。"""
        rows = self._open_rows() if self.http is not None and self.s.has_trade_keys else []
        if not rows:
            self._last_amt.clear()
            return False
        pos = await self.http("GET", "/fapi/v3/positionRisk", {}) or []
        cur = {}
        for r in rows:
            ps = r["orders"].get("ps", "BOTH")
            cur[r["id"]] = sum(float(x.get("positionAmt") or 0) for x in pos if x.get("symbol") == r["symbol"]
                               and (ps == "BOTH" or x.get("positionSide") == ps))
        changed = any(i in self._last_amt and self._last_amt[i] != a for i, a in cur.items())
        self._last_amt = cur
        if changed:
            await self.reconcile()
        return changed

    async def _sync_entry(self, row: dict, amt: float, info: dict, ps: str) -> None:
        """進場均價改用幣安部位的開倉均價。市價單回覆常沒有 avgPrice，先前記的是下單前標記價，
        會讓損益與保本止損價有偏差。只在部位數量和這筆完全相同時更新（手動加減倉後不動）。"""
        if row["be_moved"] or abs(abs(amt) - (row["qty"] or 0)) > float(info["step"]) / 2:
            return
        d = await self.http("GET", "/fapi/v3/positionRisk", {"symbol": row["symbol"]})
        x = next((x for x in d or [] if x.get("symbol") == row["symbol"] and float(x.get("positionAmt") or 0) == amt
                  and (ps == "BOTH" or x.get("positionSide") == ps)), {})
        avg = float(x.get("entryPrice") or 0)
        if avg > 0 and avg != row["entry"]:
            row["entry"] = avg
            self._update(row["id"], entry=avg)

    async def _reconcile_one(self, row: dict) -> None:
        symbol, orders = row["symbol"], row["orders"]
        ps = orders.get("ps", "BOTH")
        info = await self._symbol_info(symbol)
        amt = row["_amt"] = await self._position_amt(symbol, ps)
        sig = self.store.signal(row["signal_id"]) or {}
        if amt == 0:
            await self._cancel_own(symbol, orders)
            if orders.pop("setup", None):
                if not orders.get("sl"):
                    await self._drop_orphan_stop(symbol, "SELL" if row["direction"] == "LONG" else "BUY",
                                                 round_tick(row["stop"], info["tick"]), ps)
                self._update(row["id"], orders=orders)
            await self._finish(row, sig, info)
            return
        await self._sync_entry(row, amt, info, ps)
        if orders.get("setup") and sig.get("status") != "CLOSED":
            await self._finish_setup(row, sig, info, amt, ps)
            return
        live = await self._live_ids(symbol)

        def alive(o: dict | None) -> bool:
            return bool(o) and live is not None and (o.get("kind"), str(o.get("id"))) in live

        be_wait = False
        reduced = abs(amt) < (row["qty"] or 0) - float(info["step"]) / 2
        if not row["be_moved"] and row["tp1_qty"] and reduced and alive(orders.get("tp1")):
            # 部位變少但 TP1 單還掛著 → 不是 TP1 成交，是使用者在 App 手動減倉；止損／止盈照舊，不移保本
            if orders.get("manual_left") != abs(amt):
                orders["manual_left"] = abs(amt)
                self._update(row["id"], orders=orders, reason=f"偵測到手動減倉（剩 {fmt_num(abs(amt))}），止損／止盈照舊")
                self._say(f"✋ 實單手動減倉｜{row['market']}：剩 {fmt_num(abs(amt))}，止損／止盈照舊\n"
                          + await self._part_pnl(row, abs(amt)))
        elif not row["be_moved"] and row["tp1_qty"] and reduced:
            # TP1 已成交 → 止損移到進場價（保本），和模擬單一樣
            await self._cancel(symbol, orders.get("sl"))
            exit_side = "SELL" if amt > 0 else "BUY"
            try:
                orders["sl"] = await self._cond(symbol, exit_side, "STOP_MARKET", round_tick(row["entry"], info["tick"]),
                                                None, ps)
            except BinanceError as e:
                if e.code == STOP_EXISTS:
                    # 幣安上已有一張全部平倉的止損（使用者手動掛的，或舊止損沒撤成功）→ 部位有保護，不平倉；下一輪再試
                    be_wait = True
                    why = "TP1 已成交，但幣安上已有另一張全部平倉止損，保本止損還沒掛上（會持續重試）"
                    if row["reason"] != why:
                        self._update(row["id"], reason=why)
                        self._say(f"⚠️ 實單保本止損還沒掛上｜{row['market']}：幣安上已有另一張全部平倉的止損單，"
                                  f"請確認它的觸發價；撤掉它，機器人就會掛上保本 {round_tick(row['entry'], info['tick'])}")
                else:
                    await self._be_failed(row, sig, info, amt, e)
                    return
            else:
                self._update(row["id"], be_moved=1, orders=orders, reason="TP1 已成交，止損移到保本")
                self._say(f"🎯 實單 TP1 成交｜{row['market']}：剩餘 {fmt_num(abs(amt))}，止損移到保本 {round_tick(row['entry'], info['tick'])}\n"
                          + await self._part_pnl(row, abs(amt)))
                return
        if not be_wait and live is not None and not alive(orders.get("sl")) and not orders.get("setup"):
            if await self._position_amt(symbol, ps) != amt:
                return   # 止損正在成交（部位剛變動），不是被撤掉；下一輪再對帳
            # 止損單不見了（使用者在 App 撤掉）但部位還在 → 為了安全重新掛回（保本後掛保本價，否則原止損價）
            level = row["entry"] if row["be_moved"] else row["stop"]
            exit_side = "SELL" if amt > 0 else "BUY"
            try:
                orders["sl"] = await self._cond(symbol, exit_side, "STOP_MARKET", round_tick(level, info["tick"]), None, ps)
                self._update(row["id"], orders=orders, reason=f"止損單被撤掉，已重新掛回 {round_tick(level, info['tick'])}")
                self._say(f"🛡 實單止損被撤｜{row['market']}：已重新掛回 {round_tick(level, info['tick'])}"
                          f"（不想讓機器人管這筆，請直接在 App 全部平倉）")
            except BinanceError as e:
                if e.code != STOP_EXISTS:
                    orders.pop("sl", None)
                    await self._cancel_own(symbol, orders)
                    await self._market_close(symbol, amt, info["step"], ps, cap=row["qty"])
                    await self._finish(row, sig, info, note=f"止損單被撤且價格已越過止損，市價平倉（{e}）")
                    return
                # 使用者換成自己的全部平倉止損 → 部位有保護，不平倉、不重掛，繼續往下看模擬單是否已出場
                why = "機器人的止損單已不在，沿用幣安上另一張全部平倉止損"
                if row["reason"] != why:
                    self._update(row["id"], reason=why)
                    self._say(f"🛡 實單止損｜{row['market']}：{why}，請確認它的觸發價")
            else:
                return
        if sig.get("status") == "CLOSED":
            # 模擬單已出場（趨勢反轉、持有到期等）→ 實單跟著平倉
            await self._cancel_own(symbol, orders)
            await self._market_close(symbol, amt, info["step"], ps, cap=row["qty"])
            await self._finish(row, sig, info, note=f"跟隨模擬單出場（{sig.get('exit_reason')}）")

    async def _be_failed(self, row: dict, sig: dict, info: dict, amt: float, e: BinanceError) -> None:
        """保本止損掛不上：價格已經回到（或越過）保本價會「立刻觸發」（-2021）→ 直接市價平倉，等同模擬單的保本出場。
        其他錯誤也一樣平倉：舊止損已撤，不能留沒有止損的部位。"""
        symbol, orders = row["symbol"], row["orders"]
        orders.pop("sl", None)
        await self._cancel_own(symbol, orders)
        await self._market_close(symbol, amt, info["step"], orders.get("ps", "BOTH"), cap=row["qty"])
        why = "TP1 後價格已回到保本價，市價平倉（等同保本出場）" if e.code == -2021 \
            else f"保本止損掛單失敗，已市價平倉：{e}"
        self._update(row["id"], be_moved=1, orders=orders)
        row["be_moved"] = 1
        await self._finish(row, sig, info, note=why)

    async def _fills(self, row: dict, closed: float, tries: int = 3) -> tuple[float, float, bool, float | None]:
        """這筆單進場後的成交：(已實現損益, 手續費, 是否完整, 最後一次平倉成交的秒數)。
        closed：應已平掉的數量；剛成交時幣安成交紀錄可能慢一點才出現，不足就隔 1 秒再問，最多問 tries 次。"""
        start = int((row["opened_at"] or row["created_at"]) * 1000) - 60_000
        side = "SELL" if row["direction"] == "LONG" else "BUY"
        ps = row["orders"].get("ps", "BOTH")
        pnl, fee, ts = 0.0, 0.0, None
        for i in range(tries):
            if i:
                await asyncio.sleep(FILL_RETRY_S)
            trades = await self.http("GET", "/fapi/v1/userTrades",
                                     {"symbol": row["symbol"], "startTime": start, "limit": 1000}) or []
            pnl = sum(float(t.get("realizedPnl") or 0) for t in trades)
            fee = sum(float(t.get("commission") or 0) for t in trades)
            out = [t for t in trades if t.get("side") == side and (ps == "BOTH" or t.get("positionSide") == ps)]
            got = sum(float(t.get("qty") or 0) for t in out)
            ts = max((float(t.get("time") or 0) for t in out), default=0) / 1000 or None
            if got >= closed * (1 - 1e-6):
                return pnl, fee, True, ts
        return pnl, fee, False, ts

    def _pnl_text(self, row: dict, net: float, fee: float) -> str:
        """盈虧金額與 %。% ＝ 淨盈虧 ÷ 這筆單進場時的整筆保證金，TP1 和最後出場用同一個分母。"""
        margin = (row["qty"] or 0) * (row["entry"] or 0) / self.s.trade_leverage
        pct = f"（{net / margin * 100:+.2f}%，以保證金 {margin:,.0f} U 計）" if margin > 0 else ""
        return f"{net:+,.2f} U{pct}，已扣手續費 {fee:,.2f} U"

    async def _part_pnl(self, row: dict, left: float) -> str:
        """部分平倉（TP1、手動減倉）通知用的已實現盈虧；查不到就明說，不影響對帳。"""
        try:
            pnl, fee, full, _ = await self._fills(row, (row["qty"] or 0) - left)
            if full:
                net = pnl - fee
                return f"{'🟢 已實現盈利' if net >= 0 else '🔴 已實現虧損'} {self._pnl_text(row, net, fee)}"
        except Exception as e:  # noqa: BLE001
            log.warning("part pnl %s: %s", row["symbol"], e)
        return "已實現盈虧暫時查不到，請看幣安 App"

    async def _finish(self, row: dict, sig: dict, info: dict, note: str | None = None) -> None:
        pnl = fee = 0.0
        full = False
        try:
            pnl, fee, full, _ = await self._fills(row, row["qty"] or 0)
        except BinanceError as e:
            log.warning("userTrades %s: %s", row["symbol"], e)
        net = pnl - fee
        reason = note or ("交易所出場（止損／止盈成交或在 App 手動平倉）"
                          + (f"（模擬單：{sig.get('exit_reason')}）" if sig.get("exit_reason") else ""))
        self._update(row["id"], status="CLOSED", closed_at=int(self.now_fn()), pnl_u=net, fee_u=fee,
                     exit_reason=sig.get("exit_reason"), reason=reason)
        head = f"實單出場｜{row['market']} {'做多' if row['direction'] == 'LONG' else '做空'}"
        if full:
            whole = "總" if row["be_moved"] else ""
            self._say(f"{'🟢' if net >= 0 else '🔴'} {head}：{whole}{'盈利' if net >= 0 else '虧損'} "
                      f"{self._pnl_text(row, net, fee)}\n{reason}")
        else:
            self._say(f"⚪ {head}：盈虧暫時查不到完整成交紀錄，請看幣安 App\n{reason}")

    async def _close_row(self, row: dict, note: str) -> None:
        info = await self._symbol_info(row["symbol"])
        ps = row["orders"].get("ps", "BOTH")
        await self._cancel_own(row["symbol"], row["orders"])
        amt = await self._position_amt(row["symbol"], ps)
        await self._market_close(row["symbol"], amt, info["step"], ps, cap=row["qty"])
        await self._finish(row, self.store.signal(row["signal_id"]) or {}, info, note=note)

    async def close_all(self) -> int:
        """手動全部平倉（網頁按鈕或指令）。"""
        n = 0
        async with self._lock:
            for row in self._unconfirmed_rows():   # 還沒確認的進場單也要查，成交了就一起平
                try:
                    await self._resolve_entry(row)
                except Exception as e:  # noqa: BLE001
                    log.warning("resolve entry %s: %s", row["id"], e)
            for row in self._open_rows():
                await self._close_row(row, "手動全部平倉")
                n += 1
        return n

    async def test_run(self, market: str = "BTC", direction: str = "LONG", say=print) -> bool:
        """測試網演練（使用者 2026-12-19「假裝開幾單測試」）：用假訊號走完整流程
        進場 → 止損／TP1／TP3 → 模擬 TP1 成交（手動減倉）→ 對帳把止損移保本 → 平倉。
        不經過訊號表，不算進模擬單績效；只在測試網能跑，不看開關與四個下單條件。"""
        if self.env != "testnet":
            say("只能在測試網演練（TRADE_ENV=testnet）。")
            return False
        if self.http is None:
            say("沒有設定 API 金鑰（BINANCE_API_KEY／BINANCE_API_SECRET）。")
            return False
        symbol = f"{market.upper()}USDT"
        d = direction.upper()
        sgn = 1 if d == "LONG" else -1
        mark = float((await self.http("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False))["markPrice"])
        sid = -(int(self.now_fn() * 1000) % 2_000_000_000) - 1   # 負數 id：不會撞到真訊號
        sig = {"id": sid, "market": f"測試 {market.upper()}", "direction": d, "mode": "live",
               "entry": mark, "stop": mark * (1 - sgn * 0.02), "tp1": mark * (1 + sgn * 0.01), "tp2": None,
               "tp3": mark * (1 + sgn * 0.03), "exit_plan": "half_tp1_be_tp3", "status": "OPEN", "params": {}}
        ext = await self._external(symbol)
        if ext:
            say(f"❌ {symbol}：{ext}。換一個幣演練。")
            return False
        say(f"1/4 測試進場：{symbol} {'做多' if d == 'LONG' else '做空'}，現價 {mark:g}"
            f"（止損 −2%、TP1 +1%、TP3 +3%）")
        async with self._lock:
            rid = await self._open(sig, symbol)
        row = next((r for r in self._open_rows() if r["id"] == rid), None)
        if row is None:
            bad = self.store._one("SELECT status, reason FROM live_trades WHERE id=?", (rid,))
            say(f"❌ 進場失敗：{bad['reason'] if bad else '?'}")
            return False
        o = row["orders"]
        say(f"2/4 已成交 {row['qty']:g} @ {row['entry']:g}；掛單：止損 {'✅' if 'sl' in o else '❌'}、"
            f"TP1 {'✅' if 'tp1' in o else '❌'}、TP3 {'✅' if 'tp3' in o else '❌'}")
        ok_be = False
        try:
            info = await self._symbol_info(symbol)
            await self._cancel(symbol, o.get("tp1"))
            await self._market_close(symbol, sgn * (row["tp1_qty"] or 0), info["step"], o.get("ps", "BOTH"))   # 假裝 TP1 成交
            async with self._lock:
                await self._reconcile_one(row)
            after = self.store._one("SELECT status, be_moved, reason FROM live_trades WHERE id=?", (rid,))
            ok_be = bool(after and after["be_moved"])
            if after and after["status"] == "OPEN":
                say(f"3/4 模擬 TP1 成交後，止損移到保本：{'✅' if ok_be else '❌'}")
            else:
                # 演練時價格就在進場價附近，保本止損常常會「立刻觸發」→ 程式改成直接市價平倉，這也是正確的處理
                say(f"3/4 模擬 TP1 成交後：{after['reason'] if after else '?'} {'✅' if ok_be else '❌'}")
        except Exception as e:  # noqa: BLE001
            say(f"❌ 演練中途出錯：{e}")
        finally:
            # 不管成功失敗都收乾淨：撤掉所有掛單、平掉部位
            row = next((r for r in self._open_rows() if r["id"] == rid), None)
            try:
                if row is not None:
                    async with self._lock:
                        await self._close_row(row, "測試單：演練結束平倉")
                else:
                    cur = next((r for r in self.rows(200) if r["id"] == rid), None)
                    if cur and cur["status"] != "CLOSED":
                        ps = cur["orders"].get("ps", "BOTH")
                        await self._cancel_own(symbol, cur["orders"])
                        amt = await self._position_amt(symbol, ps)
                        await self._market_close(symbol, amt, (await self._symbol_info(symbol))["step"], ps,
                                                 cap=cur["qty"])
            except Exception as e:  # noqa: BLE001
                say(f"❌ 收尾平倉失敗：{e}（請執行 --close-all）")
        cur = next((r for r in self.rows(200) if r["id"] == rid), None)
        left = await self._position_amt(symbol, (cur or {}).get("orders", {}).get("ps", "BOTH"))
        say(f"4/4 掛單已撤、部位已平，剩餘部位 {left:g} {'✅' if left == 0 else '❌'}")
        return ok_be and left == 0


def build(settings: Settings, store, client: httpx.AsyncClient, notify: Callable[[str], Any] | None = None) -> Trader:
    from app.sources.base import get_json
    logging.getLogger("httpx").setLevel(logging.WARNING)   # 不把簽名過的下單網址寫進 log
    http = None
    if settings.has_trade_keys and settings.trade_env in URLS:
        http = BinanceFutures(URLS[settings.trade_env], settings.binance_api_key, settings.binance_api_secret, client)

    async def public(path: str, params: dict | None):
        return await get_json(client, PUBLIC + path, params)
    return Trader(settings, store, http=http, public=public, notify=notify)


# ------------------------------------------------------------------ CLI
def _cli() -> None:
    """python -m app.trader --check | --on | --off | --close-all | --test-order [幣] [LONG|SHORT]"""
    import sys

    from app.config import load_settings
    from app.store import Store
    s = load_settings()
    store = Store(s.db_path)
    arg = sys.argv[1] if len(sys.argv) > 1 else "--check"

    async def run() -> None:
        async with httpx.AsyncClient(timeout=15) as client:
            def notify(m: str) -> None:
                print(m)
                if s.alerts_enabled and s.telegram_bot_token and s.telegram_chat_id:
                    err = send_tg(m)
                    if err:
                        print(f"（Telegram 送出失敗：{err}）")

            def send_tg(m: str) -> str | None:
                """同步送出；失敗或被限速（429）最多再試 2 次。回傳錯誤說明（不含 token）。"""
                from app.alerts import _tg
                err = None
                for _ in range(3):
                    try:
                        r = _tg(s.telegram_bot_token, "sendMessage", chat_id=s.telegram_chat_id, text=m,
                                disable_web_page_preview=True)
                        j = r.json() if r.content else {}
                        if r.status_code == 200 and j.get("ok"):
                            return None
                        err = f"HTTP {r.status_code} {j.get('description', '')}"
                        wait = float((j.get("parameters") or {}).get("retry_after") or 1)
                    except Exception as e:  # noqa: BLE001
                        err, wait = type(e).__name__, 2.0
                    time.sleep(min(wait, 10))
                return err
            t = build(s, store, client, notify=notify)
            if arg == "--on":
                t.set_switch(True)
                print("自動下單開關：開。", "目前狀態：" + (t.blocked_reason() or f"可以下單（{t.env}）"))
            elif arg == "--off":
                t.set_switch(False)
                print("自動下單開關：關（不再開新單；已有部位的止損／止盈照常）")
            elif arg == "--test-order":
                mk = sys.argv[2] if len(sys.argv) > 2 else "BTC"
                dr = sys.argv[3] if len(sys.argv) > 3 else "LONG"
                ok = await t.test_run(mk, dr)
                print("✅ 測試網演練全部通過" if ok else "❌ 演練沒有全部通過，請把上面的訊息截圖給我（不要截到金鑰）")
            elif arg == "--close-all":
                print(f"已平倉 {await t.close_all()} 筆")
            else:
                print(f"環境：{t.env}（{URLS.get(t.env, '?')}）")
                print(f"金鑰：{'已設定' if s.has_trade_keys else '沒有'}")
                if t.http is None:
                    return
                acc = await t.http("GET", "/fapi/v3/account", {})
                usdt = next((x for x in acc.get("assets", []) if x.get("asset") == "USDT"), {})
                print(f"USDT 錢包餘額：{float(usdt.get('walletBalance') or 0):,.2f}｜可用：{float(acc.get('availableBalance') or usdt.get('availableBalance') or 0):,.2f}")
                dual = await t.http("GET", "/fapi/v1/positionSide/dual", {})
                print("持倉模式：" + ("雙向（可以用，機器人會用 LONG／SHORT 邊下單）" if dual.get("dualSidePosition") else "單向 ✅"))
                pos = await t.http("GET", "/fapi/v3/positionRisk", {})
                mine = {r["symbol"] for r in t._open_rows()}
                ext = sorted({x["symbol"] for x in pos or [] if float(x.get("positionAmt") or 0) != 0} - mine)
                print("手動／其他部位（機器人不會碰、也不會在這些幣下單）：" + ("、".join(ext) if ext else "沒有"))
                f = await t._funding("BTCUSDT")
                print(f"BTC 資金費率（8h）：{f['rate_8h'] * 100:+.4f}%")
                from app.markets import CORE, SIGNAL_OFF
                alts = s.trade_radar and bool(s.trade_radar_strategies)
                coins = " ".join(m.key for m in CORE if m.kind == "core" and m.key not in SIGNAL_OFF)
                core_st = "、".join(STRATEGY_NAMES.get(x, x) for x in s.trade_core_strategies) \
                    + f"；{' '.join(sorted(UTBOT_MARKETS))} 另下 {STRATEGY_NAMES['utbot']}；{' '.join(sorted(FIVE_BAR_MARKETS))} 另下 {STRATEGY_NAMES['five_bar']}"
                print(f"下單幣種：主幣 {coins}（只下 {core_st}）" + (f"＋雷達小幣（只下 {'、'.join(STRATEGY_NAMES.get(x, x) for x in s.trade_radar_strategies)}；"
                                                  "下單前檢查幣安合約有上市、最小下單量與價格精度，不合就跳過並記錄）"
                                                  if alts else "（雷達小幣不下）"))
                print(f"下單條件：主幣只下 {core_st}"
                      + (f"｜小幣只下 {'、'.join(STRATEGY_NAMES.get(x, x) for x in s.trade_radar_strategies)}" if alts else "")
                      + f"｜止損 ≤ {s.trade_hard_stop_pct:g}%（超過 {s.trade_max_stop_pct:g}% 倉位減半）｜資金費率反向不超過 {s.trade_funding_max * 100:.2f}%"
                      + (f"（小幣 {s.trade_radar_funding_max * 100:.2f}%）" if alts else "")
                      + "（8h）"
                      + (f"｜每小時結算的幣：主幣不做、小幣費率不分方向不超過 ±{s.trade_radar_1h_funding_max * 100:.3f}%（每小時單次）"
                         if alts else "｜不做每小時結算的幣")
                      + f"｜共振：主幣 ≥ {s.trade_min_mtf}/4"
                      + ((f"、小幣 ≥ {s.trade_radar_min_mtf}/4" if s.trade_radar_min_mtf > 0 else "、小幣不看幾個同向") + "、小幣只做空" if alts else "")
                      + ("；標示不利都不下" if s.trade_skip_adverse else "")
                      + "｜資金流中性或有利"
                      + ("｜主幣週末不開單（週六 08:00～週一 05:00）" if s.trade_core_weekend_pause else ""))
                print(f"風控：{t.margin_mode_text}｜主幣每筆 {s.trade_margin_u:,.0f} U × {s.trade_leverage:g} 倍"
                      + (f"｜小幣每筆 {s.trade_radar_margin_u:,.0f} U × {s.trade_leverage:g} 倍" if alts else "")
                      + f"｜最多 {s.trade_max_positions} 筆"
                      f"｜當日虧損上限 {s.trade_daily_loss_u:,.0f} U")
                print("開關狀態：" + (t.blocked_reason() or "可以下單"))
    try:
        asyncio.run(run())
    except BinanceError as e:
        print("幣安回應錯誤：", e)


if __name__ == "__main__":
    _cli()
