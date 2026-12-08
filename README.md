# Crypto AI Trading Intelligence（區塊鏈 AI 智能體交易系統）

> 一個持續學習、迭代、累積與進化的長期專案。
> 目前階段：**v0.3.0 — 策略驗證、市場狀態、資金異動、小幣雷達**（只做分析與播報，不下單）

## 快速開始

| 想做的事 | 怎麼做 |
|----------|--------|
| 部署到 Oracle Cloud、取得公開 HTTPS 網址 | 照 [docs/deploy/oracle-cloud.md](docs/deploy/oracle-cloud.md) 一步一步做（從註冊帳號開始） |
| 在自己電腦用 Docker 執行 | `cp .env.example .env` → `docker compose up -d --build app` → 打開 <http://localhost:8000> |
| 不用 Docker 執行 | `./run.sh` → 打開 <http://localhost:8000>（需要 Python 3.11 以上） |
| 沒有網路或只想看畫面 | 在 `.env` 設 `DEMO_MODE=1`（使用合成資料，網頁會標示「示範資料」） |
| 跑測試 | `pip install -r requirements-dev.txt && pytest` |
| 加盯其他幣 | 主機 `.env` 設 `WATCHLIST=PEPE,WIF,…` 後重啟 |
| 多處修改、備份還原 | 見 [docs/workflow.md](docs/workflow.md) |

## v0.3.0 新增

- **更多策略**（全部先過回測驗證）：Vegas＋量能出場、SuperTrend＋震盪過濾、ADX＋隨機 RSI（1H，只回測）。
- **策略驗證**：每個策略在每個市場用前 70% 資料、後 30% 資料分開算扣成本後的平均 R；兩段都賺且樣本夠才「通過」。結果顯示在網頁，Telegram 只播通過的策略。啟動後自動跑，之後每 24 小時重跑。
- **市場狀態（四道門）**：週期 → 趨勢（結構＋Vegas，衝突標「有分歧」）→ 關鍵位（支撐／壓力區）→ 訊號；附 ADX、震盪指數、MACD、日線方向。
- **資金異動**：持倉量 3h／6h／24h、資金費率 3 天累計、散戶／大戶多空比、主動買賣比；超過門檻記為事件、標示防追高，並追蹤事後 4／24 小時走勢。
- **小幣**：HYPE、ZEC 固定納入；`WATCHLIST` 可加任何永續合約（完整跑策略與回測）；「小幣雷達」分頁全市場掃描（成交額、上市天數過濾，門檻可調），只監控資金異動、不發策略訊號。
- **備份還原**：`scripts/backup.sh`、`scripts/restore.sh`。

### 容量（Oracle 1GB 免費主機）

- 記憶體：程式常駐約 50–100MB（上限 384MB）；回測一次只載入一個市場的歷史（約 7MB），算完就釋放。
- 交易所請求：每 5 分鐘每個市場約 9 次（K 線、報價、資金數據）；小幣雷達每 15 分鐘約 3＋3×候選數 次。幣安合約資料介面上限為每 IP 每 5 分鐘 1000 次，固定 7 個＋自選 30 個＋雷達 30 候選約用 350 次，留有餘裕。
- 建議自選幣 ≤ 30（`MAX_WATCHLIST`）。更多的幣請交給小幣雷達看資金面，覺得值得再加進自選。

## 第一版功能（v0.2.0）

- **市場**：BTC、ETH、SOL、黃金（XAU）、WTI 原油（CL），皆為交易所 USDT 永續合約，4 小時 K 線。
- **資料來源**：幣安 → OKX → Bybit 依序備援；任何一家回應 HTTP 451／403（地區或機房 IP 被拒）或連不上時，自動改用下一家，並在網頁上標示目前來源與錯誤。
- **訊號**（只用規則定義清楚的部分，每個指標只負責一件事）：
  - Vegas 隧道回踩：EMA 排列定方向、回踩隧道定位置、ATR 分檔止損、1R 出一半後保本、3R 出場。
  - MACD 柱背離：雙／三背離進場、確認 K 線極值外加 1 ATR 止損、1.1R 全部出場。
- **評分**：進場、止損、目標在發布時鎖定；之後只用其後已收盤 K 線判定。勝率同時顯示「碰到 TP1」與「最終出場（扣成本）」；R 已扣手續費、滑價與資金費率；顯示樣本數，少於 30 筆會警告。
- **即時與回測分開**：上線後 K 線收盤 15 分鐘內偵測到的才算「即時」；遲到的另外標示、不計績效；上線前的歷史只當「回測」參考。
- **網頁**：深色、手機優先；市場分頁、績效卡、累積 R 曲線、每月結果、最近訊號、訊號詳情（含 K 線圖與理由）。
- **Telegram 播報**：選用，預設關閉；機密只放在主機的 `.env`。

## 專案目標

1. 自動監控及分析加密貨幣、黃金、原油市場。
2. 主動發掘具備交易價值的做多、做空機會。
3. 自動播報重要行情、資金異動及交易訊號。
4. 透過簡潔、直觀的網頁呈現分析結果。
5. 最終部署於 Oracle Cloud，24 小時持續運作。
6. 提供公開 HTTPS 網址，任何持有網址的人皆可直接瀏覽。

## 市場範圍

| 市場 | 狀態 |
|------|------|
| 加密貨幣 | ✅ 納入 |
| 黃金 | ✅ 納入 |
| 原油 | ✅ 納入 |
| 那斯達克／美股指數 | ❌ 不做 |

## 核心原則

- **交易價值優先**：每個功能都必須回答「它如何幫助做出更好的交易判斷？」
- **資料可靠性**：資料來源、延遲與失效情況必須明確標示。
- **分析品質**：訊號需可回測、可解釋、可追蹤績效。
- **使用體驗**：網頁簡潔直觀，重點一眼可見。
- **不盲目複製**：參考專案只吸收經過分析、確認有價值的部分。
- **不過度設計**：不擅自增加不必要的功能；架構隨研究逐步定案。

## 研究與迭代流程

每當收到新的參考專案（GitHub 專案、交易策略、分析工具或研究資料）：

1. 深入理解其核心邏輯、功能及技術架構。
2. 判斷哪些功能或策略值得吸收。
3. 分析是否能改善現有系統。
4. 以 [`docs/knowledge/_template.md`](docs/knowledge/_template.md) 撰寫研究筆記，存入 [`docs/knowledge/references/`](docs/knowledge/references/)，並更新 [知識庫索引](docs/knowledge/README.md)。
5. 提出整合與改良建議，登錄於 [整合建議追蹤](docs/knowledge/integration-backlog.md)。
6. **經使用者確認後才實施**；重大技術決策記錄為 [ADR](docs/decisions/README.md)。

## 目錄結構

```
.
├── README.md                     專案說明（本檔）
├── CLAUDE.md                     給 AI 助手的工作規範與記憶入口
├── CHANGELOG.md                  版本變更紀錄
├── VERSION                       目前版本號
├── app/                          服務程式（Python／FastAPI）
│   ├── sources/                  行情來源（binance、okx、bybit、demo）
│   ├── strategies.py             訊號規則
│   ├── grading.py                事後評分（含成本）
│   ├── engine.py                 掃描流程
│   └── static/                   網頁
├── tests/                        測試
├── Dockerfile、docker-compose.yml、Caddyfile、.env.example、run.sh
└── docs/
    ├── roadmap.md                階段規劃（非定案）
    ├── architecture.md           系統架構（草案，隨研究演進）
    ├── knowledge/                持久化知識庫
    │   ├── README.md             知識庫索引
    │   ├── _template.md          參考專案研究筆記範本
    │   ├── integration-backlog.md 整合建議與決策狀態追蹤
    │   └── references/           每個參考專案一份研究筆記
    ├── deploy/                   部署指南（Oracle Cloud）
    ├── decisions/                架構決策紀錄（ADR）
    └── devlog/                   開發日誌（依日期）
```

## 版本管理

- 使用 Git，所有變更透過 Pull Request 合併至 `main`。
- 版本號遵循 [語意化版本 SemVer](https://semver.org/lang/zh-TW/)：`MAJOR.MINOR.PATCH`。
  - `0.x.y` 期間代表架構尚在演進，介面可能變動。
  - MINOR：新增功能或模組；PATCH：修正與小幅調整。
- 版本號記錄於 [`VERSION`](VERSION)，每次發版更新 [`CHANGELOG.md`](CHANGELOG.md) 並建立 Git 標籤 `vX.Y.Z`。

## 目前狀態

- 版本：`0.3.0`
- 已完成：基礎架構、知識庫（R001–R008）、網頁版、Oracle Cloud 部署、策略驗證、四道門市場狀態、資金異動、小幣雷達
- 下一步：看主機上的真實回測結果，淘汰未通過的策略；累積即時樣本；依知識庫建議逐步擴充（見 [整合建議追蹤](docs/knowledge/integration-backlog.md)）
