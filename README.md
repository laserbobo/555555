# Crypto AI Trading Intelligence（區塊鏈 AI 智能體交易系統）

> 一個持續學習、迭代、累積與進化的長期專案。
> 目前階段：**Phase 0 — 基礎架構與知識庫**（尚未實作任何交易功能）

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
└── docs/
    ├── roadmap.md                階段規劃（非定案）
    ├── architecture.md           系統架構（草案，隨研究演進）
    ├── knowledge/                持久化知識庫
    │   ├── README.md             知識庫索引
    │   ├── _template.md          參考專案研究筆記範本
    │   ├── integration-backlog.md 整合建議與決策狀態追蹤
    │   └── references/           每個參考專案一份研究筆記
    ├── decisions/                架構決策紀錄（ADR）
    └── devlog/                   開發日誌（依日期）
```

程式碼目錄（如 `src/`）將在第一個功能確認實作時才建立，避免過早定案。

## 版本管理

- 使用 Git，所有變更透過 Pull Request 合併至 `main`。
- 版本號遵循 [語意化版本 SemVer](https://semver.org/lang/zh-TW/)：`MAJOR.MINOR.PATCH`。
  - `0.x.y` 期間代表架構尚在演進，介面可能變動。
  - MINOR：新增功能或模組；PATCH：修正與小幅調整。
- 版本號記錄於 [`VERSION`](VERSION)，每次發版更新 [`CHANGELOG.md`](CHANGELOG.md) 並建立 Git 標籤 `vX.Y.Z`。

## 目前狀態

- 版本：`0.1.0`
- 已完成：專案基礎架構、知識庫、開發紀錄、決策紀錄機制
- 下一步：等待第一個參考專案
