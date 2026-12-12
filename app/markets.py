"""監控標的。範圍（使用者確認 2026-12-08）：加密貨幣、黃金、原油；不做那斯達克。

2026-12-08 使用者要求加入小幣：HYPE、ZEC 列為固定標的（group="alt"，異動門檻較寬）；
其他小幣由 app/radar.py 每輪動態篩選，只做資金異動監控，不跑策略訊號。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Market:
    key: str
    name: str
    group: str  # crypto / gold / oil
    symbols: dict  # source -> instrument id
    note: str = ""
    kind: str = "core"  # core 固定／watch 自選／radar 雷達自動加入


CORE: tuple[Market, ...] = (
    Market("BTC", "比特幣 BTC", "crypto",
           {"binance": "BTCUSDT", "okx": "BTC-USDT-SWAP", "bybit": "BTCUSDT", "demo": "BTC"}),
    Market("ETH", "以太幣 ETH", "crypto",
           {"binance": "ETHUSDT", "okx": "ETH-USDT-SWAP", "bybit": "ETHUSDT", "demo": "ETH"}),
    Market("SOL", "Solana SOL", "crypto",
           {"binance": "SOLUSDT", "okx": "SOL-USDT-SWAP", "bybit": "SOLUSDT", "demo": "SOL"}),
    Market("HYPE", "Hyperliquid HYPE", "alt",
           {"binance": "HYPEUSDT", "okx": "HYPE-USDT-SWAP", "bybit": "HYPEUSDT", "demo": "HYPE"},
           note="小幣：波動大、歷史較短；止損依 ATR 自動放寬，回測樣本較少。"),
    Market("ZEC", "Zcash ZEC", "alt",
           {"binance": "ZECUSDT", "okx": "ZEC-USDT-SWAP", "bybit": "ZECUSDT", "demo": "ZEC"},
           note="小幣：波動大、流動性較主流幣低；止損依 ATR 自動放寬。"),
    Market("XAU", "黃金 XAU", "gold",
           {"binance": "XAUUSDT", "okx": "XAU-USDT-SWAP", "bybit": "XAUUSDT", "demo": "XAU"},
           note="交易所 USDT 永續合約，24 小時交易；傳統市場休市時（週末、假日）流動性較低、價差較大。"),
    Market("CL", "WTI 原油", "oil",
           {"binance": "CLUSDT", "okx": "CL-USDT-SWAP", "bybit": "CLUSDT", "demo": "CL"},
           note="追蹤 WTI 原油期貨的 USDT 永續合約；傳統市場休市時流動性較低、價差較大。"),
)

# MARKETS／MARKET_BY_KEY 會被 set_watchlist() 就地擴充（其他模組 import 的是同一個物件）
MARKETS: list[Market] = list(CORE)
MARKET_BY_KEY: dict[str, Market] = {m.key: m for m in MARKETS}


def watch_market(coin: str, kind: str = "watch") -> Market:
    """使用者自選的小幣：三家交易所用一致的命名規則（幣安 XXXUSDT、OKX XXX-USDT-SWAP、Bybit XXXUSDT）。
    某家沒上市時該來源會回錯誤，自動改用下一家。"""
    c = coin.strip().upper()
    return Market(c, c, "alt", {"binance": f"{c}USDT", "okx": f"{c}-USDT-SWAP",
                                "bybit": f"{c}USDT", "demo": c},
                  note=("自選小幣（WATCHLIST）：波動大、流動性較低；策略結果需看回測驗證。" if kind == "watch"
                        else "小幣雷達自動加入（資金異動前段）：只用幣安資料；未納入策略驗證，訊號信心較低。"),
                  kind=kind)


def set_watchlist(coins: list[str], limit: int) -> list[str]:
    """把 WATCHLIST 加進監控清單（去重、排除固定標的、最多 limit 個）。回傳實際加入的幣。"""
    radar = [m for m in MARKETS if m.kind == "radar"]
    del MARKETS[len(CORE):]
    for k in list(MARKET_BY_KEY):
        if k not in {m.key for m in CORE}:
            del MARKET_BY_KEY[k]
    added: list[str] = []
    for coin in coins:
        c = coin.strip().upper()
        if not c or not c.isalnum() or c in MARKET_BY_KEY or len(added) >= limit:
            continue
        m = watch_market(c)
        MARKETS.append(m)
        MARKET_BY_KEY[c] = m
        added.append(c)
    for m in radar:
        if m.key not in MARKET_BY_KEY:
            MARKETS.append(m)
            MARKET_BY_KEY[m.key] = m
    return added


def set_radar_markets(coins: list[str]) -> None:
    """雷達自動追蹤的幣（只走幣安，因為雷達本身只掃幣安）。固定與自選的幣不重複加入。"""
    for m in [m for m in MARKETS if m.kind == "radar"]:
        MARKETS.remove(m)
        MARKET_BY_KEY.pop(m.key, None)
    for coin in coins:
        if coin in MARKET_BY_KEY:
            continue
        m = watch_market(coin, kind="radar")
        m = Market(m.key, m.name, m.group, {"binance": f"{coin}USDT", "demo": coin}, m.note, "radar")
        MARKETS.append(m)
        MARKET_BY_KEY[coin] = m
