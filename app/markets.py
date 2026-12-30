"""監控標的。範圍（使用者確認 2026-12-08）：加密貨幣、黃金、原油；不做那斯達克。
2026-12-13 使用者：補 XRP、NEAR、AAVE（與 BTC/ETH/SOL 同等對待）；黃金 XAU、WTI 原油改成「只看圖表」
（kind="chart"）：網頁只留頂部報價列與圖表，不掃策略、不做資金異動事件、不通知、不開模擬單、不回測。
XAU／CL 以前的訊號紀錄留在資料庫，但不顯示在主要區塊（見 CHART_ONLY）。

2026-12-08 使用者要求加入小幣：HYPE、ZEC 列為固定標的（group="alt"，異動門檻較寬）；
其他小幣由 app/radar.py 每輪動態篩選，只做資金異動監控，不跑策略訊號。

2026-12-13 使用者：NEAR、AAVE、HYPE、ZEC 名稱只顯示代號；BTC、ETH、SOL、XRP 保留原標籤。
2026-12-20 使用者：主幣新增 AVAX、LTC、LINK（完整市場，含自動下單主幣名單），名稱只顯示代號。
2026-12-20 使用者：ZEC 移出主幣（不掃描、不出新訊號、不通知、不開模擬單、不回測、不自動下單）。
舊紀錄保留並照主幣顯示；移除前還沒出場的模擬單繼續追蹤到出場（見 RETIRED）。
2026-12-31 使用者：HYPE 也移出主幣（做法同 ZEC），而且雷達小幣與自選都不再加入（見 NO_SIGNAL）。
2026-12-31 使用者：BTC 看板留著，但不發訊號、不開模擬單（見 SIGNAL_OFF）；同日 SOL、XRP 也比照辦理。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Market:
    key: str
    name: str
    group: str  # crypto / alt / gold / oil
    symbols: dict  # source -> instrument id
    note: str = ""
    kind: str = "core"  # core 固定／watch 自選／radar 雷達自動加入／chart 只看圖表（不分析）


CORE: tuple[Market, ...] = (
    Market("BTC", "比特幣 BTC", "crypto",
           {"binance": "BTCUSDT", "okx": "BTC-USDT-SWAP", "bybit": "BTCUSDT", "demo": "BTC"}),
    Market("ETH", "以太幣 ETH", "crypto",
           {"binance": "ETHUSDT", "okx": "ETH-USDT-SWAP", "bybit": "ETHUSDT", "demo": "ETH"}),
    Market("SOL", "Solana SOL", "crypto",
           {"binance": "SOLUSDT", "okx": "SOL-USDT-SWAP", "bybit": "SOLUSDT", "demo": "SOL"}),
    Market("XRP", "瑞波幣 XRP", "crypto",
           {"binance": "XRPUSDT", "okx": "XRP-USDT-SWAP", "bybit": "XRPUSDT", "demo": "XRP"}),
    Market("NEAR", "NEAR", "crypto",
           {"binance": "NEARUSDT", "okx": "NEAR-USDT-SWAP", "bybit": "NEARUSDT", "demo": "NEAR"}),
    Market("AAVE", "AAVE", "crypto",
           {"binance": "AAVEUSDT", "okx": "AAVE-USDT-SWAP", "bybit": "AAVEUSDT", "demo": "AAVE"}),
    Market("AVAX", "AVAX", "crypto",
           {"binance": "AVAXUSDT", "okx": "AVAX-USDT-SWAP", "bybit": "AVAXUSDT", "demo": "AVAX"}),
    Market("LTC", "LTC", "crypto",
           {"binance": "LTCUSDT", "okx": "LTC-USDT-SWAP", "bybit": "LTCUSDT", "demo": "LTC"}),
    Market("LINK", "LINK", "crypto",
           {"binance": "LINKUSDT", "okx": "LINK-USDT-SWAP", "bybit": "LINKUSDT", "demo": "LINK"}),
    Market("XAU", "黃金 XAU", "gold",
           {"binance": "XAUUSDT", "okx": "XAU-USDT-SWAP", "bybit": "XAUUSDT", "demo": "XAU"},
           note="只看圖表與報價（2026-12-13 起不做分析、訊號、通知、模擬單、回測）。交易所 USDT 永續合約，傳統市場休市時流動性較低。",
           kind="chart"),
    Market("CL", "WTI 原油", "oil",
           {"binance": "CLUSDT", "okx": "CL-USDT-SWAP", "bybit": "CLUSDT", "demo": "CL"},
           note="只看圖表與報價（2026-12-13 起不做分析、訊號、通知、模擬單、回測）。追蹤 WTI 原油期貨的 USDT 永續合約。",
           kind="chart"),
)

# 已移出主幣的標的：不在 MARKETS（網頁頁籤、回測、下單都不含），
# 引擎只在它還有「進行中」模擬單時抓 K 線，把那些單追蹤到出場，不產生新訊號。
RETIRED: tuple[Market, ...] = (
    Market("ZEC", "ZEC", "alt",
           {"binance": "ZECUSDT", "okx": "ZEC-USDT-SWAP", "bybit": "ZECUSDT", "demo": "ZEC"},
           note="小幣：波動大、流動性較主流幣低；止損依 ATR 自動放寬。",
           kind="retired"),
    Market("HYPE", "HYPE", "alt",
           {"binance": "HYPEUSDT", "okx": "HYPE-USDT-SWAP", "bybit": "HYPEUSDT", "demo": "HYPE"},
           note="小幣：波動大、歷史較短；止損依 ATR 自動放寬。",
           kind="retired"),
)
RETIRED_BY_KEY: dict[str, Market] = {m.key: m for m in RETIRED}

# 完全不出訊號的幣（使用者 2026-12-31「訊號拔掉他」）：移出主幣後，雷達小幣與 WATCHLIST 也不能再把它加回來。
# ZEC 不在這裡：它移出主幣時沒有這個要求，雷達仍可能選到它。
NO_SIGNAL: frozenset[str] = frozenset({"HYPE"})

# 看板照留、但不產生新訊號的主幣（使用者 2026-12-31「btc 看板幫我留著 但他就不發訊號也不下模擬單」、「SOL跟XRP 都移除 但主板還留著」）：
# 報價、圖表、分析卡照常更新，舊紀錄與績效照留；已開的單追蹤到出場。沒有新訊號，所以通知、模擬單、自動下單都不會有。
# kind 仍是 core，其他幣的評分照樣用 BTC 的 K 線；雷達與自選也因此加不進來。要恢復時從這裡拿掉即可。
SIGNAL_OFF: frozenset[str] = frozenset({"BTC", "SOL", "XRP"})

# 只看圖表的標的：資料庫舊紀錄保留，網頁主要區塊（持倉、最近訊號、通知、績效、資金異動）不顯示
CHART_ONLY: frozenset[str] = frozenset(m.key for m in CORE if m.kind == "chart")

# 使用者 2026-12-31「把小幣雷達也先移除頁面」「網頁只留主幣的」：雷達小幣的分頁、持倉、訊號、統計、通知、舊紀錄都不顯示。
# 資料庫照留、雷達照掃、已開的單照追蹤；例外是還沒平倉的實單（真錢），仍列在「自動下單」。
# v0.4.165（2026-12-31「小幣這樣回歸上線好了」）：True＝顯示新規則（params.radar_pass）的小幣單與統計；
# 更早的小幣紀錄仍隱藏。雷達掃描分頁另外由 SHOW_RADAR_TAB 控制，維持不顯示。
SHOW_ALTS = True
SHOW_RADAR_TAB = False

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


def alt_record(market: str, radar_paper: bool = False) -> bool:
    """這筆紀錄是不是雷達小幣的。已移出主幣的（ZEC、HYPE）在主幣時期的紀錄算主幣；自選幣不算小幣。"""
    if radar_paper:
        return True
    if market in {m.key for m in CORE} or market in RETIRED_BY_KEY:
        return False
    m = MARKET_BY_KEY.get(market)
    return m is None or m.kind == "radar"


def off_page(market: str, params: dict | None = None) -> bool:
    """網頁不顯示：只看圖表的標的（黃金、原油）的舊紀錄，以及不是新規則（radar_pass）的雷達小幣紀錄。"""
    p = params or {}
    return market in CHART_ONLY or (alt_record(market, bool(p.get("radar_paper"))) and not (SHOW_ALTS and p.get("radar_pass")))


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
        if not c or not c.isalnum() or c in MARKET_BY_KEY or c in NO_SIGNAL or len(added) >= limit:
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
        if coin in MARKET_BY_KEY or coin in NO_SIGNAL:
            continue
        m = watch_market(coin, kind="radar")
        m = Market(m.key, m.name, m.group, {"binance": f"{coin}USDT", "demo": coin}, m.note, "radar")
        MARKETS.append(m)
        MARKET_BY_KEY[coin] = m
