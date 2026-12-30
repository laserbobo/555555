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
    telegram_max_per_hour: int = 60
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
    # 使用者 2026-12-13：回測全部固定＋自選幣都能跑，網頁可勾選；空＝全部（黃金、原油、雷達幣不回測）
    backtest_markets: tuple[str, ...] = ()
    radar_enabled: bool = True
    radar_interval_sec: int = 900
    radar_min_turnover_usd: float = 20_000_000
    radar_min_age_days: int = 30
    radar_candidates: int = 30
    radar_max_coins: int = 20
    radar_deep: int = 10
    # 幣安自動下單（使用者 2026-12-19）：預設關閉、測試網
    trade_enabled: bool = False
    trade_env: str = "testnet"          # testnet / live
    trade_live_confirm: str = ""
    binance_api_key: str = field(default="", repr=False)
    binance_api_secret: str = field(default="", repr=False)
    trade_admin_token: str = field(default="", repr=False)
    trade_margin_u: float = 3000.0      # 主幣每筆保證金（使用者 2026-12-31 由 2000 改：名目 15000 U）
    trade_leverage: float = 5.0         # 槓桿（主幣名目 = 保證金 × 槓桿 = 15000 U）
    trade_margin_mode: str = "isolated"   # isolated 逐倉（使用者 2026-12-29 試改全倉後改回）／cross 全倉；只影響新開的單
    trade_max_positions: int = 10
    trade_daily_loss_u: float = 2100.0  # 台北時間當天已實現虧損達到就停開新單（使用者 2026-12-31 由 1800 改）
    trade_funding_max: float = 0.0001   # 資金費率（8h）反向超過 0.01% 就不下單（使用者 2026-12-20 由 0.05% 改）
    # 使用者 2026-12-21：雷達小幣（有模擬單的）也自動下單，規則同主幣，但只下這些策略（Vegas＋量能出場）。
    # 舊的 TRADE_CORE_ONLY 已不再使用；自選幣（WATCHLIST）仍不下。
    # 使用者 2026-12-21：主幣只下 MACD 柱背離（其他策略照樣通知／模擬單，只是不真的下單）。
    trade_core_strategies: tuple = ("macd_div",)
    trade_radar: bool = True
    trade_radar_strategies: tuple = ()   # 使用者 2026-12-31：雷達小幣全部停用
    trade_radar_margin_u: float = 2000.0  # 雷達小幣每筆保證金（× trade_leverage 5 倍＝名目 10000 U；使用者 2026-12-22）
    trade_max_tick_pct: float = 0.2     # 價格最小跳動超過現價 0.2% 視為精度太粗，跳過
    trade_min_mtf: int = 2              # 主幣多周期共振至少 2/4（使用者 2026-12-22 由 3/4 改）
    trade_radar_funding_max: float = 0.0005  # 雷達小幣的資金費率上限（8h）0.05%；主幣用 trade_funding_max（使用者 2026-12-22）
    # 每 1 小時結算的雷達小幣也下單，但每小時單次費率（不換算）不分方向不得超過 ±0.015%；主幣仍不做 1 小時結算的幣（使用者 2026-12-22）
    trade_radar_1h_funding_max: float = 0.00015
    trade_radar_min_mtf: int = 0        # 雷達小幣的共振門檻；0＝不看共振（使用者 2026-12-21）
    trade_skip_adverse: bool = True     # 共振標示是「不利」就不下單，主幣小幣都一樣（使用者 2026-12-22）
    trade_max_stop_pct: float = 5.0     # 止損距離超過 5% → 實單保證金 × trade_far_stop_size（使用者 2026-12-22 由 8% 改）
    trade_far_stop_size: float = 0.5   # 止損過遠時的倉位比例（使用者 2026-12-21：砍半，主幣小幣都一樣）
    trade_hard_stop_pct: float = 10.0  # 止損超過 10% 一律不下實單（使用者 2026-12-21）
    # 使用者 2026-12-21：主幣週末不下實單，台北時間週六 08:00 起到週一 05:00 止（模擬單／通知照常）
    trade_core_weekend_pause: bool = True

    @property
    def has_trade_keys(self) -> bool:
        return bool(self.binance_api_key and self.binance_api_secret)

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "app.db")


def _radar_strategies() -> tuple:
    """雷達小幣下實單的策略。已對雷達小幣停用的策略（不會有新訊號）即使寫在 .env 也略過，頁面才不會顯示成還在下。"""
    from app.strategies import RADAR_OFF_STRATEGIES
    names = (x.strip() for x in os.environ.get("TRADE_RADAR_STRATEGIES", "").split(","))
    return tuple(x for x in names if x and x not in RADAR_OFF_STRATEGIES)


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
        telegram_max_per_hour=_env_int("TELEGRAM_MAX_PER_HOUR", 60),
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
        backtest_markets=tuple(c.strip().upper() for c in os.environ.get("BACKTEST_MARKETS", "").split(",")
                               if c.strip()),
        radar_enabled=_env_bool("RADAR_ENABLED", True),
        radar_interval_sec=_env_int("RADAR_INTERVAL_SEC", 900),
        radar_min_turnover_usd=_env_float("RADAR_MIN_TURNOVER_USD", 20_000_000),
        radar_min_age_days=_env_int("RADAR_MIN_AGE_DAYS", 30),
        radar_candidates=_env_int("RADAR_CANDIDATES", 30),
        radar_max_coins=_env_int("RADAR_MAX_COINS", 20),
        radar_deep=_env_int("RADAR_DEEP", 10),
        trade_enabled=_env_bool("TRADE_ENABLED", False),
        trade_env=os.environ.get("TRADE_ENV", "testnet").strip().lower() or "testnet",
        trade_live_confirm=os.environ.get("TRADE_LIVE_CONFIRM", "").strip(),
        binance_api_key=os.environ.get("BINANCE_API_KEY", "").strip(),
        binance_api_secret=os.environ.get("BINANCE_API_SECRET", "").strip(),
        trade_admin_token=os.environ.get("TRADE_ADMIN_TOKEN", "").strip(),
        trade_margin_u=_env_float("TRADE_MARGIN_U", 3000.0),
        trade_leverage=_env_float("TRADE_LEVERAGE", 5.0),
        trade_margin_mode="cross" if os.environ.get("TRADE_MARGIN_MODE", "").strip().lower() == "cross" else "isolated",
        trade_max_positions=_env_int("TRADE_MAX_POSITIONS", 10),
        trade_daily_loss_u=_env_float("TRADE_DAILY_LOSS_U", 2100.0),
        trade_funding_max=_env_float("TRADE_FUNDING_MAX", 0.0001),
        trade_core_strategies=tuple(x.strip() for x in os.environ.get("TRADE_CORE_STRATEGIES", "macd_div").split(",")
                                    if x.strip()),
        trade_radar=_env_bool("TRADE_RADAR", True),
        trade_radar_strategies=_radar_strategies(),
        trade_radar_margin_u=_env_float("TRADE_RADAR_MARGIN_U", 2000.0),
        trade_max_tick_pct=_env_float("TRADE_MAX_TICK_PCT", 0.2),
        trade_min_mtf=_env_int("TRADE_MIN_MTF", 2),
        trade_radar_funding_max=_env_float("TRADE_RADAR_FUNDING_MAX", 0.0005),
        trade_radar_1h_funding_max=_env_float("TRADE_RADAR_1H_FUNDING_MAX", 0.00015),
        trade_radar_min_mtf=_env_int("TRADE_RADAR_MIN_MTF", 0),
        trade_skip_adverse=_env_bool("TRADE_SKIP_ADVERSE", True),
        trade_max_stop_pct=_env_float("TRADE_MAX_STOP_PCT", 5.0),
        trade_far_stop_size=_env_float("TRADE_FAR_STOP_SIZE", 0.5),
        trade_hard_stop_pct=_env_float("TRADE_HARD_STOP_PCT", 10.0),
        trade_core_weekend_pause=_env_bool("TRADE_CORE_WEEKEND_PAUSE", True),
    )
