"""設定：全部來自環境變數，機密不進版控。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    v = os.environ.get(name)
    return int(v) if v not in (None, "") else default


@dataclass(frozen=True)
class CostModel:
    """每筆交易成本假設（單邊，比例）。預設採保守的 taker 費率。"""

    fee_rate: float = 0.0005        # 0.05% 手續費（單邊）
    slippage_rate: float = 0.0002   # 0.02% 滑價（單邊）
    funding_rate_8h: float = 0.0001  # 每 8 小時 0.01% 資金費率（保守視為成本）

    def snapshot(self) -> dict:
        return {"fee_rate": self.fee_rate, "slippage_rate": self.slippage_rate,
                "funding_rate_8h": self.funding_rate_8h}


@dataclass(frozen=True)
class Settings:
    data_dir: str = "./data"
    sources: tuple[str, ...] = ("binance", "okx", "bybit")
    demo_mode: bool = False
    scan_interval_sec: int = 300
    history_bars: int = 3000
    timeframe: str = "4h"
    costs: CostModel = field(default_factory=CostModel)
    alerts_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    public_url: str = ""
    http_timeout_sec: float = 15.0
    backtest_enabled: bool = False
    backtest_nice: int = 10        # 回測子行程優先權（越大越讓出 CPU）
    backtest_mem_mb: int = 300     # 回測子行程虛擬記憶體上限（0 = 不限）
    backtest_interval_sec: int = 86400
    alert_unvalidated: bool = False
    alert_flows: bool = False
    telegram_max_per_hour: int = 20
    account_usdt: float = 15000.0   # （舊）以風險 % 算倉位時的本金；固定倉位後不再用於金額
    position_u: float = 15000.0     # 使用者 2026-12-09：每筆交易固定倉位 15000 U（名目，不加槓桿）
    paper_grades: tuple[str, ...] = ("A", "B1", "B2")
    paper_require_validated: bool = True
    paper_any_grade: bool = True   # 使用者 2026-12-09：策略通過回測就開模擬單，不看四道門等級（回測驗證本來就涵蓋所有等級）
    paper_radar: bool = True   # 2026-12-09 使用者：雷達小幣策略通過也開模擬單（損益另計）
    paper_trial: tuple[str, ...] = ()   # 2026-12-09 使用者取消試驗組：D 跟其他策略一樣，通過才開單，否則觀察
    risk_pct: float = 10.0   # 使用者 2026-12-09：每筆風險 10%（15000 U → 每筆最多虧 1500 U）
    alert_grades: tuple[str, ...] = ("A", "B1", "B2")
    radar_signals: bool = True
    radar_signal_max: int = 15
    radar_keep_hours: int = 72
    watchlist: tuple[str, ...] = ()
    max_watchlist: int = 30
    backtest_markets: tuple[str, ...] = ("BTC", "ETH", "SOL")   # 使用者 2026-12-12：回測只跑這三個（即時不受影響）
    radar_enabled: bool = True
    radar_interval_sec: int = 900
    radar_min_turnover_usd: float = 20_000_000
    radar_min_age_days: int = 30
    radar_candidates: int = 30
    radar_max_coins: int = 20
    radar_deep: int = 10

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "app.db")


def load_settings() -> Settings:
    demo = _env_bool("DEMO_MODE", False)
    sources = tuple(s.strip() for s in os.environ.get(
        "DATA_SOURCES", "binance,okx,bybit").split(",") if s.strip())
    if demo:
        sources = ("demo",)
    return Settings(
        data_dir=os.environ.get("DATA_DIR", "./data"),
        sources=sources,
        demo_mode=demo,
        scan_interval_sec=_env_int("SCAN_INTERVAL_SEC", 300),
        history_bars=_env_int("HISTORY_BARS", 3000),
        costs=CostModel(
            fee_rate=_env_float("FEE_RATE", 0.0005),
            slippage_rate=_env_float("SLIPPAGE_RATE", 0.0002),
            funding_rate_8h=_env_float("FUNDING_RATE_8H", 0.0001),
        ),
        alerts_enabled=_env_bool("ALERTS_ENABLED", False),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", ""),
        public_url=os.environ.get("PUBLIC_URL", ""),
        http_timeout_sec=_env_float("HTTP_TIMEOUT_SEC", 15.0),
        backtest_enabled=_env_bool("BACKTEST_ENABLED", False),
        backtest_nice=_env_int("BACKTEST_NICE", 10),
        backtest_mem_mb=_env_int("BACKTEST_MEM_MB", 300),
        backtest_interval_sec=_env_int("BACKTEST_INTERVAL_SEC", 86400),
        alert_unvalidated=_env_bool("ALERT_UNVALIDATED", False),
        alert_flows=_env_bool("ALERT_FLOWS", False),
        telegram_max_per_hour=_env_int("TELEGRAM_MAX_PER_HOUR", 20),
        account_usdt=_env_float("SIM_CAPITAL_U", 15000.0),
        position_u=_env_float("SIM_POSITION_U", 15000.0),
        paper_grades=tuple(g.strip().upper() for g in os.environ.get("PAPER_GRADES", "A,B1,B2").split(",") if g.strip()),
        paper_require_validated=_env_bool("PAPER_REQUIRE_VALIDATED", True),
        paper_any_grade=_env_bool("PAPER_ANY_GRADE", True),
        paper_radar=_env_bool("PAPER_RADAR", True),
        risk_pct=_env_float("SIM_RISK_PCT", 10.0),
        alert_grades=tuple(g.strip().upper() for g in os.environ.get("ALERT_GRADES", "A,B1,B2").split(",") if g.strip()),
        radar_signals=_env_bool("RADAR_SIGNALS", True),
        radar_signal_max=_env_int("RADAR_SIGNAL_MAX", 15),
        radar_keep_hours=_env_int("RADAR_KEEP_HOURS", 72),
        watchlist=tuple(c.strip().upper() for c in os.environ.get("WATCHLIST", "").split(",") if c.strip()),
        max_watchlist=_env_int("MAX_WATCHLIST", 30),
        backtest_markets=tuple(c.strip().upper() for c in os.environ.get("BACKTEST_MARKETS", "BTC,ETH,SOL").split(",")
                               if c.strip()),
        radar_enabled=_env_bool("RADAR_ENABLED", True),
        radar_interval_sec=_env_int("RADAR_INTERVAL_SEC", 900),
        radar_min_turnover_usd=_env_float("RADAR_MIN_TURNOVER_USD", 20_000_000),
        radar_min_age_days=_env_int("RADAR_MIN_AGE_DAYS", 30),
        radar_candidates=_env_int("RADAR_CANDIDATES", 30),
        radar_max_coins=_env_int("RADAR_MAX_COINS", 20),
        radar_deep=_env_int("RADAR_DEEP", 10),
    )
