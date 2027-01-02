#!/usr/bin/env bash
# 檢查這台主機能不能連到各交易所的公開行情（不需要任何金鑰）。
# 用法：bash scripts/check-sources.sh
set -u
check() {
  local name="$1" url="$2"
  local code
  code=$(curl -s -o /tmp/check-src.out -w '%{http_code}' -m 15 "$url")
  local verdict
  case "$code" in
    200) if grep -q '"code":"0"\|"retCode":0\|^\[\[' /tmp/check-src.out 2>/dev/null || head -c 2 /tmp/check-src.out | grep -q '\[\['; then verdict="✅ 可用"; else verdict="⚠️ 有回應但內容異常：$(head -c 120 /tmp/check-src.out)"; fi ;;
    451|403) verdict="❌ 被拒（HTTP $code，這個地區或機房 IP 被封鎖）" ;;
    000) verdict="❌ 連不上（逾時或網路問題）" ;;
    *) verdict="⚠️ HTTP $code：$(head -c 120 /tmp/check-src.out)" ;;
  esac
  printf '%-28s %s\n' "$name" "$verdict"
}
echo "== 幣安 Binance =="
check "BTC"  "https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=4h&limit=2"
check "XRPUSDT"  "https://fapi.binance.com/fapi/v1/klines?symbol=XRPUSDT&interval=4h&limit=2"
check "NEARUSDT" "https://fapi.binance.com/fapi/v1/klines?symbol=NEARUSDT&interval=4h&limit=2"
check "AAVEUSDT" "https://fapi.binance.com/fapi/v1/klines?symbol=AAVEUSDT&interval=4h&limit=2"
check "AVAXUSDT" "https://fapi.binance.com/fapi/v1/klines?symbol=AVAXUSDT&interval=4h&limit=2"
check "LTCUSDT" "https://fapi.binance.com/fapi/v1/klines?symbol=LTCUSDT&interval=4h&limit=2"
check "LINKUSDT" "https://fapi.binance.com/fapi/v1/klines?symbol=LINKUSDT&interval=4h&limit=2"
echo "== OKX =="
check "BTC"  "https://www.okx.com/api/v5/market/candles?instId=BTC-USDT-SWAP&bar=4H&limit=2"
check "XRP-USDT-SWAP" "https://www.okx.com/api/v5/market/candles?instId=XRP-USDT-SWAP&bar=4H&limit=2"
echo "== Bybit =="
check "BTC"  "https://api.bybit.com/v5/market/kline?category=linear&symbol=BTCUSDT&interval=240&limit=2"
check "XRPUSDT" "https://api.bybit.com/v5/market/kline?category=linear&symbol=XRPUSDT&interval=240&limit=2"
echo
echo "只要每個市場至少有一家「✅ 可用」，網頁就能顯示資料（系統會自動改用可用的那家）。"
echo "可在 .env 的 DATA_SOURCES 調整優先順序，例如 DATA_SOURCES=okx,binance,bybit"
