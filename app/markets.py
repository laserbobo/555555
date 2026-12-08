"""監控標的。範圍（使用者確認 2026-12-08）：加密貨幣、黃金、原油；不做那斯達克。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Market:
    key: str
    name: str
    group: str  # crypto / gold / oil
    symbols: dict  # source -> instrument id
    note: str = ""


MARKETS: tuple[Market, ...] = (
    Market("BTC", "比特幣 BTC", "crypto",
           {"binance": "BTCUSDT", "okx": "BTC-USDT-SWAP", "bybit": "BTCUSDT", "demo": "BTC"}),
    Market("ETH", "以太幣 ETH", "crypto",
           {"binance": "ETHUSDT", "okx": "ETH-USDT-SWAP", "bybit": "ETHUSDT", "demo": "ETH"}),
    Market("SOL", "Solana SOL", "crypto",
           {"binance": "SOLUSDT", "okx": "SOL-USDT-SWAP", "bybit": "SOLUSDT", "demo": "SOL"}),
    Market("XAU", "黃金 XAU", "gold",
           {"binance": "XAUUSDT", "okx": "XAU-USDT-SWAP", "bybit": "XAUUSDT", "demo": "XAU"},
           note="交易所 USDT 永續合約，24 小時交易；傳統市場休市時（週末、假日）流動性較低、價差較大。"),
    Market("CL", "WTI 原油", "oil",
           {"binance": "CLUSDT", "okx": "CL-USDT-SWAP", "bybit": "CLUSDT", "demo": "CL"},
           note="追蹤 WTI 原油期貨的 USDT 永續合約；傳統市場休市時流動性較低、價差較大。"),
)

MARKET_BY_KEY = {m.key: m for m in MARKETS}
