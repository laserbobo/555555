# 多處修改的工作流程（聊天裡的 Claude ＋ 你自己的電腦 ＋ 雲端主機）

目標：你在任何地方改，都不會互相蓋掉；主機永遠只跑 GitHub 上的版本。

## 三個角色

| 地方 | 做什麼 | 不做什麼 |
|------|--------|----------|
| GitHub `laserbobo/555555` | 唯一的「正本」 | — |
| 聊天裡的 Claude | 在 `claude/...` 分支改，推上去，開 PR | 不直接改 `main` |
| 你的電腦 | 自己的分支改，推上去 | 不直接改 `main` |
| Oracle 主機 | 只 `git pull` 拿版本來跑；放 `.env` 與資料庫 | 不在主機上改程式碼 |

## 你自己的電腦第一次設定

```bash
git clone https://github.com/laserbobo/555555.git
cd 555555
./run.sh            # 本機試跑（http://localhost:8000）；想用假資料：DEMO_MODE=1 ./run.sh
```

## 每次要改東西

```bash
git checkout main && git pull                  # 1. 先拿最新
git checkout -b jim/改什麼                      # 2. 開自己的分支（名稱用 jim/ 開頭）
# …修改…
git add -A && git commit -m "說明改了什麼"       # 3. 存檔
git push -u origin jim/改什麼                   # 4. 推上去，在 GitHub 開 PR、合併到 main
```

規則（避免衝突）：
1. **一個分支只做一件事**，做完就合併，不要放很久。
2. **Claude 用 `claude/` 開頭的分支，你用 `jim/` 開頭**，兩邊不會改到同一個分支。
3. 要改同一個檔案前，先 `git pull` 拿最新；合併時 GitHub 若顯示衝突，可在聊天裡請 Claude 處理。
4. 設定值（自選幣、門檻、Telegram）**寫在主機 `.env`，不寫進程式**，所以兩邊改程式都不會動到它。

## 更新主機（任何一邊合併之後）

```bash
cd ~/trading-intel && sudo bash scripts/backup.sh && git pull && sudo docker compose --profile https up -d --build
```

目前主機跟的是 PR #1 的分支 `claude/project-thread-8z83dc`。PR 合併到 `main` 之後改成跟 `main`（只需做一次）：

```bash
cd ~/trading-intel && git fetch origin && git checkout main && git pull
```

## .env（機密與設定，只在主機上）

- `.env` 不進 git（`.gitignore` 已排除）。範本是 `.env.example`，新版本加的設定都會列在裡面。
- 遺失時：`cp .env.example .env`，再填回 `SITE_ADDRESS`、`PUBLIC_URL`，有用 Telegram 的話填回 token 與 chat id（token 可在 @BotFather 用 `/token` 重新產生）。
- 備份檔裡含 `.env`，所以備份檔權限是 600，不要上傳到公開地方。

## 備份與還原

```bash
sudo bash scripts/backup.sh                     # 資料庫＋.env → ~/trading-intel-backups/（保留最近 14 份）
sudo bash scripts/restore.sh ~/trading-intel-backups/backup-XXXX.tar.gz              # 還原資料庫
sudo bash scripts/restore.sh ~/trading-intel-backups/backup-XXXX.tar.gz --with-env   # 換新主機時連 .env 一起還原
```

- 備份用 SQLite 線上備份，服務不用停。還原前會先自動備份目前狀態。
- 想每天自動備份：`sudo crontab -e` 加一行
  `30 4 * * * cd /home/ubuntu/trading-intel && bash scripts/backup.sh >/dev/null 2>&1`
- 換主機：新主機照部署指南裝好 → 把備份檔 `scp` 過去 → `restore.sh … --with-env`。
