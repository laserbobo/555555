# 0002 — 第一版技術選型

- 狀態：已接受
- 日期：2026-12-09
- 相關：使用者要求「整合並做出可安裝、可執行、在雲端跑的網頁」（2026-12-08）；I-001、I-002

## 背景
需要一個能 24 小時在 Oracle Cloud 免費主機（最小 1 GB 記憶體）上運作、容易維護的第一版。

## 決策
- 後端：Python 3.12＋FastAPI＋uvicorn；HTTP 用 httpx。只有 3 個執行期相依套件。
- 儲存：SQLite 單一檔案（`data/app.db`），WAL 模式。
- 前端：純 HTML／CSS／JavaScript，圖表自行用 SVG 繪製，不依賴外部 CDN 或第三方圖表庫。
- 封裝：Docker＋docker compose；公開 HTTPS 用 Caddy 自動申請 Let's Encrypt 憑證。
- 不複製任何參考專案的程式碼（R002、R008 無授權條款）。

## 理由與影響
- 套件少、記憶體小，E2.1.Micro（1 GB）也能跑。
- SQLite 足以應付 5 個市場的 4 小時 K 線與訊號；之後若擴充到大量標的或 1 分鐘資料再評估。
- Caddy 免手動處理憑證，適合非專業維運。
