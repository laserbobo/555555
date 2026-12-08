# 變更紀錄（Changelog）

格式參考 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版本號遵循 [SemVer](https://semver.org/lang/zh-TW/)。

## [Unreleased]

## [0.4.0] - 2026-12-09

### 新增
- 使用者的六大交易模型（R009，`app/models.py`）：A 日線支撐阻力、B 趨勢線第三點、C 水平二測、D 圖表結構（雙頂底、頭肩）、E 震盪區間、F 單邊趨勢延續。模糊詞全部轉成可調參數；進即時訊號與 70／30 扣成本驗證，網頁顯示模型字母與各模型績效。
- 網頁通知中心：🔔 未讀數、即時訊號與資金異動列表、可選瀏覽器通知與提示音（不需金鑰）；頁首顯示每個通知管道開或關。
- 雷達前段小幣自動跑策略與模型（`RADAR_SIGNALS`），訊號標「信心較低」；雷達分頁顯示追蹤中的幣。
- Telegram：每小時上限、測試指令 `python -m app.alerts --test`、設定教學；預設仍關閉（使用者決定先只用網頁通知）。

### 變更
- Telegram 規則：回測「未通過」不播、「樣本不足」標信心較低（原本只播通過）。
- 新加入的市場或策略，第一次掃描之前的歷史一律算回測，不產生大量遲到訊號。
- `Signal` 移到 `app/signal.py`。測試 43 → 49 項。

## [0.3.0] - 2026-12-09

### 新增
- 策略：Vegas＋量能出場（R004）、SuperTrend＋震盪指數過濾（R004）、ADX＋隨機 RSI 1H（R004，只回測）；評分支援「規則出場」與 1R 出半後移動出場。
- 策略驗證回測（I-009）：樣本內 70%／樣本外 30%，扣成本；單一市場與各策略合計判定；報告存在 `/data/backtest-report.md` 與網頁；啟動後自動跑、每 24 小時重跑；`python -m app.backtest`。
- Telegram 只播回測「通過」的策略（`ALERT_UNVALIDATED=1` 可關閉此把關）。
- 市場狀態「四道門」（R002，I-004）：結構＋Vegas、支撐壓力區、近期訊號；ADX、震盪指數、MACD、日線方向。
- 資金異動（R005，I-007／I-013／I-015）：OI 多時間窗、資金費率累計、散戶／大戶多空比、主動買賣比；象限標籤、防追高、冷卻、事後 4／24 小時追蹤；選用 Telegram 播報。
- 小幣：HYPE、ZEC 固定標的；`WATCHLIST` 自選任何永續合約；小幣雷達（I-021：全市場輕掃描 → 候選持倉量 → 前段四道門），門檻全部可用環境變數調整。
- 網頁：市場狀態卡、資金數據、資金異動列表、策略驗證表、小幣雷達分頁、策略驗證標記。
- `scripts/backup.sh`、`scripts/restore.sh`（已實測備份與還原）；`docs/workflow.md` 多處修改流程。
- 測試 27 → 43 項。

### 變更
- 回測一次只載入一個市場的歷史，以符合 1GB 主機記憶體。

## [0.2.0] - 2026-12-09

### 新增
- 第一個可執行的網頁版（FastAPI＋SQLite，ADR-0002）：
  - 市場：BTC、ETH、SOL、黃金 XAU、WTI 原油 CL（USDT 永續，4 小時 K 線）。
  - 行情來源層：幣安 → OKX → Bybit 自動備援，處理 HTTP 451／403 封鎖（ADR-0003）；示範模式（合成資料）。
  - 訊號：Vegas 隧道回踩（ATR 分檔止損、1R 出半保本、3R）、MACD 柱背離（雙／三背離、1.1R）。
  - 事後評分：發布即鎖定；計入手續費、滑價、資金費率；同 K 線先後不明一律算止損；即時／遲到／回測分開統計。
  - 網頁：深色手機版，市場分頁、績效卡（R）、累積 R 曲線、每月結果、最近訊號、訊號詳情。
  - 選用 Telegram 播報（預設關閉）。
- Docker／docker compose／Caddy（自動 HTTPS）、`run.sh`、`.env.example`。
- Oracle Cloud 部署指南 `docs/deploy/oracle-cloud.md`。
- 27 項測試（指標、策略、評分、統計、來源解析、備援、鎖定欄位）。
- ADR-0002、ADR-0003；整合建議狀態更新。

## [0.1.0] - 2026-12-08

### 新增
- 專案基礎架構：README（目標與原則）、目錄結構、版本管理規範。
- 持久化知識庫 `docs/knowledge/`：索引、參考專案研究範本、整合建議追蹤表。
- 架構決策紀錄 `docs/decisions/`（ADR-0001：採用 ADR 記錄決策）。
- 開發日誌 `docs/devlog/`。
- 階段規劃 `docs/roadmap.md` 與架構草案 `docs/architecture.md`。
- `CLAUDE.md`：AI 助手工作規範。
- 知識庫參考：R001 sa-signal.com 訊號績效頁（UI 參考）、R002 four-door-desk、R003 trend-workbench、R004 十指標交易法、R005 妖幣監控播報（UI 參考）、R008 加密交易雷達自裝包。
- README 新增市場範圍：加密貨幣、黃金、原油（不做那斯達克）。

### 移除
- 原有測試用 README 內容（10 筆 "Commit N line" 佔位文字）。
