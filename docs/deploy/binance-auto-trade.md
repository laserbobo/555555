# 幣安自動下單：測試網設定步驟（v0.4.101）

> 全程先用**測試網**（假錢）。正式盤要另外加確認字串，現在不要開。

## 下單規則
- 只下主幣（BTC ETH SOL XRP NEAR AAVE HYPE ZEC；`TRADE_CORE_ONLY`），雷達／自選幣不下。
- 只跟「模擬持倉」同一批訊號（即時、開模擬單的），遲到單不下。
- 另外五個條件全部通過才下單，否則只記「跳過」與原因：
  0. 止損距離 ≤ 8%（`TRADE_MAX_STOP_PCT`；訊號進場價算一次、下單前用現價再算一次）。模擬單仍是 10%。
  1. 資金費率（換算 8 小時）不能和方向反太多：做多時 > +0.01%、做空時 < −0.01% 就跳過（剛好 0.01% 基準費率放行）（`TRADE_FUNDING_MAX`）。
  2. 每 1 小時結算資金費率的幣先跳過。
  3. 多周期共振 ≥ 3/4（`TRADE_MIN_MTF`）。
  4. 資金流（CVD）是「中性」或「有利」。
- 風控：同時最多 5 筆（`TRADE_MAX_POSITIONS`）、台北時間當天已實現虧損達 1800 U 停開新單（`TRADE_DAILY_LOSS_U`）、同幣已有部位不再開。
- 每筆：保證金 2000 U × 5 倍、逐倉（名目 10000 U）。市價進場 → 掛止損（整個部位）→ TP1（只出模擬單同樣比例：有 TP3 的 70%、其他 50%）→ 有 TP3 的再掛 TP3。
- TP1 成交後，止損自動移到進場價（保本）。模擬單因趨勢反轉或持有到期出場時，實單市價跟著平倉。
- 止損掛不上 → 立刻市價平倉，不留沒有止損的單。

## 和模擬單的差距
- 進場價是實際成交價（訊號後幾分鐘），止損／止盈價和模擬單一樣，所以每筆 R 會略有不同。
- 交易所用「最新成交價」觸發止損／止盈；模擬單用 K 線高低點，結果大致一致，但影線剛好碰到時可能一邊有一邊沒有。
- 超級趨勢要等 1H 收盤確認才下單（和模擬單一樣）。

## 步驟 1：建立測試網 API 金鑰
1. 打開 https://demo.binance.com ，用幣安帳號登入，切到「合約」模擬交易。
2. 在模擬交易的 API 管理建立金鑰（系統產生）。權限只勾「合約交易」，**不要開提幣**。
3. 把 API Key 和 Secret 先存在自己電腦的記事本，**不要貼到聊天**。

## 步驟 2：寫進主機 .env
```
ssh -i "$HOME\Downloads\ssh-key-2026-12-08.key" ubuntu@168.110.2.184
cd ~/trading-intel
nano .env
```
在最下面加：
```
TRADE_ENABLED=1
TRADE_ENV=testnet
BINANCE_API_KEY=你的測試網 Key
BINANCE_API_SECRET=你的測試網 Secret
TRADE_ADMIN_TOKEN=自己取一串長一點的英數字
```
存檔：Ctrl+O、Enter、Ctrl+X。

## 步驟 3：重啟並檢查
```
sudo docker compose --profile https up -d --build
sudo docker compose exec app python -m app.trader --check
```
應看到：環境 testnet、金鑰已設定、USDT 餘額、持倉模式（單向或雙向都可以），以及機器人不會碰的手動部位。

## 步驟 4：打開開關
網頁「自動下單」區塊輸入管理密碼按「開啟」，或在主機：
```
sudo docker compose exec app python -m app.trader --on
```
關閉：按「關閉」或 `--off`（不再開新單，已有部位的止損／止盈照常）。
緊急：按「全部平倉」或 `--close-all`（同時關掉開關）。

## 正式盤（之後，等測試網跑順再說）
- 在幣安正式帳號建立新金鑰：只開「合約交易」、不開提幣、**綁 IP 168.110.2.184**。
- `.env` 改 `TRADE_ENV=live`、`TRADE_LIVE_CONFIRM=I_UNDERSTAND`，並換成正式盤金鑰。

## 演練（只限測試網）
不用等訊號，直接用假訊號跑一次完整流程（進場 → 掛止損／TP1／TP3 → 假裝 TP1 成交 → 止損移保本 → 平倉）：
```
sudo docker compose exec app python -m app.trader --test-order BTC LONG
```
可換幣或方向，例如 `--test-order ETH SHORT`。演練單在網頁標「測試 BTC」，不算模擬單績效、不算當日虧損。

## 手動單
機器人只管自己開的單：某個幣上已經有你的手動部位或掛單，就不會在那個幣下單；「全部平倉」只平機器人的單，不碰手動單。
機器人持有某個幣時，請不要在同一個幣手動加倉（止損是「整個部位平倉」，會連你的手動部分一起平）。
