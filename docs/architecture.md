# 系統架構（草案）

> 尚未定案。以下僅為概念性的模組劃分，用於歸類研究成果；具體技術選型將以 ADR 記錄。

```
 資料收集層 ──▶ 資料儲存 ──▶ 分析／訊號層 ──▶ 播報層
 (行情/鏈上/           │              │
  衍生品/情緒)         └──────▶ 網頁呈現層 ◀┘
                         (公開 HTTPS，Oracle Cloud)
```

| 模組 | 職責 | 待決事項 |
|------|------|----------|
| 資料收集 | 取得行情、資金費率、持倉量、鏈上資金流等 | 資料源、頻率、備援 |
| 資料儲存 | 時序資料與訊號歷史 | 資料庫選型 |
| 分析／訊號 | 發掘做多／做空機會，評分與解釋 | 策略框架、AI 使用方式、回測方法 |
| 播報 | 推送重要行情、資金異動、交易訊號 | 通道（網頁、Telegram 等） |
| 網頁呈現 | 簡潔直觀的儀表板 | 前端框架、更新方式 |
| 部署維運 | Oracle Cloud 24 小時運作、HTTPS | 容器化、監控、憑證 |

## v0.2.0 實際實作

```
來源層 app/sources（binance → okx → bybit 備援，或 demo）
  → engine：只取已收盤 4H K 線、檢查資料品質與是否過期
  → strategies：Vegas 隧道回踩、MACD 柱背離（ATR 止損）
  → store：訊號發布即鎖定（SQLite）
  → grading：事後評分（扣成本），分即時／遲到／回測
  → api + static：網頁與 JSON API；alerts：選用 Telegram
```
部署：Docker compose（app＋Caddy 自動 HTTPS），見 `docs/deploy/oracle-cloud.md`。
