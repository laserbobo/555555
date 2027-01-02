# 自動更新（改完程式，主機自己更新）

裝好之後，主機每 5 分鐘會去 GitHub 看一次有沒有新版。有新版才更新，沒有就什麼都不做。你不用再貼更新指令。

## 安裝（只要做一次）

SSH 進主機後貼這一行：

```bash
cd ~/trading-intel && git pull && sudo bash scripts/install-autoupdate.sh
```

裝好後會立刻用最新版重新建置一次（約 2–5 分鐘）。網頁標題下方會出現「版本 x.y.z（提交編號）・自動更新開啟・上次更新 …」。

不需要任何密碼或金鑰，主機只會從 GitHub 讀取程式。

## 它怎麼保護你

| 情況 | 會怎樣 |
|---|---|
| 沒有新版 | 什麼都不做 |
| 回測正在跑 | 延後到下一輪（不會打斷回測） |
| 主機記憶體＋swap 剩不到 400 MB | 延後到下一輪 |
| 更新前 | 先備份資料庫（同 `scripts/backup.sh`，保留最近 14 份） |
| 建置失敗，或新版啟動後 3 分鐘內健康檢查不過 | **自動退回上一版**（程式和映像都退回），網頁標題顯示紅字「更新失敗已退回」 |
| 建置失敗 | 隔 1 分鐘再試一次；還是失敗就退回，之後每 30 分鐘自動重試，同一版最多 3 輪。原因（磁碟、記憶體、網路）會寫在網頁標題 |
| 磁碟剩不到 2 GB | 建置前先清 docker 建置快取（不動資料） |
| 新版啟動後不健康 | 同一版不重試，等下一個新版 |
| 主機上的程式被手動改過 | 不更新，紀錄裡會寫原因 |

建置用低優先權（nice／ionice）執行，網站和即時訊號照常運作。資料（訊號、K 線、回測結果）放在 docker volume 裡，更新或退回都不會動到。

## 常用指令（在 `~/trading-intel` 執行）

| 想做的事 | 指令 |
|---|---|
| 看狀態與最近紀錄 | `sudo bash scripts/install-autoupdate.sh status` |
| 立刻檢查並更新 | `sudo bash scripts/install-autoupdate.sh now` |
| 關閉自動更新 | `sudo bash scripts/install-autoupdate.sh off` |
| 重新開啟 | `sudo bash scripts/install-autoupdate.sh on` |
| 改成每 10 分鐘檢查 | `sudo bash scripts/install-autoupdate.sh --interval 10` |
| 看完整紀錄 | `sudo tail -n 50 /var/log/trading-intel-autoupdate.log` |

## 追蹤哪個分支

目前追蹤 `claude/project-thread-8z83dc`（PR #1 的分支）。PR 合併到 main 之後，改追 main：

```bash
cd ~/trading-intel && sudo bash scripts/install-autoupdate.sh branch main
```

## 技術細節

- systemd：`trading-intel-autoupdate.timer`（每 N 分鐘）會觸發 `trading-intel-autoupdate.service`，執行 `scripts/autoupdate.sh`。
- 設定檔：`/etc/trading-intel-autoupdate.conf`（REPO_DIR、BRANCH、OWNER，可另設 MIN_FREE_MB）。
- 狀態：`/var/lib/trading-intel/deploy.json`，複製到容器的 `/data/deploy-status.json`，網頁從 `/api/overview` 的 `deploy` 讀取。
- 映像固定叫 `trading-intel-app:latest`，更新前另存一份 `:prev` 供退回。
