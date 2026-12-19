# AI 助手工作規範

本專案為「Crypto AI Trading Intelligence（區塊鏈 AI 智能體交易系統）」，長期迭代。使用者以繁體中文溝通（時區 Asia/Taipei）。

## 開始工作前必讀
1. `README.md`：目標與原則
2. `docs/knowledge/README.md`：已研究的參考專案與重點結論
3. `docs/knowledge/integration-backlog.md`：待確認／已確認的整合建議
4. `docs/decisions/`：已做出的架構決策
5. `docs/devlog/` 最新一篇：上次進度

## 處理新參考專案
1. 閱讀原始碼，理解核心邏輯、功能、技術架構。
2. 複製 `docs/knowledge/_template.md` 為 `docs/knowledge/references/<slug>.md` 並填寫。
3. 更新 `docs/knowledge/README.md` 索引與 `integration-backlog.md`。
4. 向使用者提出建議；**未經使用者確認，不得實作**。

## 規則
- 不盲目複製參考專案程式碼；注意授權條款。
- 不擅自新增與交易價值、資料可靠性、分析品質、使用體驗無關的功能。
- 重大技術選擇寫成 ADR（`docs/decisions/`）。
- 每次工作階段結束時於 `docs/devlog/` 追加紀錄；發版時更新 `VERSION`、`CHANGELOG.md` 並打標籤 `vX.Y.Z`。
- 使用者偏好（2026-12-12）：每輪回測對照看完後，已判定無用的結果直接從網頁拿掉（前端隱藏、後端可照算），不必再問；只留待決定或已採用的。
- 機密（API 金鑰、私鑰）一律不進版控，使用環境變數。
