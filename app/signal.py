"""訊號資料結構（策略與模型共用）。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Signal:
    strategy: str
    strategy_version: str
    direction: str            # LONG / SHORT
    bar_index: int
    bar_ts: int               # 訊號 K 線開盤時間（UTC 秒）
    entry: float
    stop: float
    tp1: float
    tp2: float | None
    tp3: float | None
    exit_plan: str            # full_at_tp1 / half_tp1_be_tp3 / half_tp1_trail / tp1_70_trail（雷達小幣）
    max_hold_bars: int
    reasons: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop)
