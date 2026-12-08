# 變更紀錄（Changelog）

格式參考 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版本號遵循 [SemVer](https://semver.org/lang/zh-TW/)。

## [Unreleased]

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
