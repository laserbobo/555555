# 部署到 Oracle Cloud（免費方案）＋公開 HTTPS 網址

這份指南從「還沒有 Oracle 帳號」開始，一步一步帶你把網頁放到雲端，24 小時運作，任何人都能用 `https://` 網址打開。

每一步都會寫：**要做什麼**、**在哪裡做**、**做對會看到什麼**、**出錯會看到什麼**。

> 整個流程大約 45–90 分鐘，大部分時間花在註冊與等候。過程中不需要寫程式。
> 本系統只做分析與播報，不需要也不會使用任何交易所的交易金鑰。

---

## 總覽

1. 註冊 Oracle Cloud 免費帳號
2. 建立一台免費的 Ubuntu 虛擬主機（VM）
3. 打開網頁需要的連接埠（80、443）
4. 從自己的電腦連進主機（SSH）
5. 在主機上安裝 Docker
6. 下載本專案、設定網址
7. 啟動，取得 HTTPS 網址
8. 日常維護（更新、備份、查看狀態）

---

## 1. 註冊 Oracle Cloud 免費帳號

**在哪裡**：瀏覽器打開 <https://www.oracle.com/cloud/free/>，按「Start for free」。

**要準備**：
- 一個 Email
- 一支可收簡訊的手機
- 一張信用卡或簽帳金融卡（只用來驗證身分，Oracle 可能做一筆小額暫時授權後退回；只要不主動升級成付費帳戶，就不會收費）

**要做什麼**：
1. 填寫國家、姓名、Email，到信箱點驗證連結。
2. 設定密碼，取一個「Cloud Account Name」（雲端帳戶名稱，之後登入會用到，記下來）。
3. **選擇 Home Region（主區域）**：這個選擇**之後不能改**，而且免費資源只能建在主區域。
   - 建議選 **Japan East (Tokyo)**、**Japan Central (Osaka)** 或 **Singapore**：離台灣近，速度快。
   - ⚠️ 幣安會拒絕某些地區的機房 IP（回應 HTTP 451），例如美國。本系統內建備援，幣安被擋時會自動改用 OKX 或 Bybit，所以就算被擋也能顯示資料。但**請不要選美國的區域**。
4. 填地址、手機驗證、信用卡驗證。

**做對會看到**：「Your account is being provisioned」或直接進入 Oracle Cloud 主控台（Console）。帳戶開通有時要等幾分鐘到一小時，Oracle 會寄信通知。

**出錯會看到**：
- 「Transaction declined」：信用卡驗證失敗。換一張卡，或確認卡片開啟了海外／網路交易。
- 註冊卡住或被拒：Oracle 有時會拒絕註冊，可換個時間、換張卡重試。

---

## 2. 建立免費的 Ubuntu 主機

**在哪裡**：登入 <https://cloud.oracle.com>，左上角選單 ☰ →「Compute」→「Instances」→「Create instance」。

**要做什麼**：
1. **Name**：隨意，例如 `trading-intel`。
2. **Image（作業系統）**：按「Change image」→ 選 **Ubuntu** → 選 **Canonical Ubuntu 24.04**（如果有 Minimal 版，選一般版即可）。
3. **Shape（機器規格）**：按「Change shape」：
   - 首選：「Ampere」→ **VM.Standard.A1.Flex**，設 **1 OCPU、6 GB 記憶體**（免費額度內，效能好）。
   - 如果建立時出現 **「Out of capacity」**（容量不足，很常見），或找不到 A1：改選「Specialty and previous generation」→ **VM.Standard.E2.1.Micro**（AMD，1 OCPU、1 GB 記憶體，標示「適用永遠免費」）。本系統在這台也跑得動，只要照第 5-1 步加 swap。
   - ⚠️ 規格清單裡**沒有**「Always Free／適用永遠免費」標示的（例如 E2.1、E3.Flex、Standard2.x）都會收費，不要選。
   - 確認規格旁邊有「Always Free-eligible」字樣。
4. **Networking**：保持預設（會自動建立虛擬網路 VCN 與公開子網），確認 **「Assign a public IPv4 address」是打勾的**。
5. **Add SSH keys（登入金鑰）**：選 **「Generate a key pair for me」**，按 **「Save private key」** 下載檔案（檔名類似 `ssh-key-2026-12-09.key`）。
   - ⚠️ 這個檔案就是主機的鑰匙，**只會讓你下載這一次**，請存到安全的地方，不要傳給別人。
6. 按最下方「Create」。

**做對會看到**：主機狀態從橘色「PROVISIONING」變成綠色「**RUNNING**」。在主機頁面的「Instance access」區塊找到 **Public IP address**（例如 `140.238.1.2`），記下來，後面會一直用到。

**出錯會看到**：
- 「Out of capacity for shape VM.Standard.A1.Flex」：照上面改用 E2.1.Micro，或過幾小時再試 A1。
- 「Service limit」或規格是灰色的：確認選的是主區域，而且規格旁標示 Always Free。

---

## 3. 打開連接埠 80、443（讓網頁可以被連到）

Oracle 有兩道防火牆，都要打開。第二道在第 5 步處理，這裡先處理雲端這一道。

**在哪裡**：主機頁面 →「Primary VNIC」區塊的 **Subnet** 連結 → 左側「Security Lists」→ 點「Default Security List for …」→「Add Ingress Rules」。

**要做什麼**：新增兩條規則（也可以在一個視窗裡按「+ Another Ingress Rule」一次新增）：

| 欄位 | 第一條 | 第二條 |
|------|--------|--------|
| Source Type | CIDR | CIDR |
| Source CIDR | `0.0.0.0/0` | `0.0.0.0/0` |
| IP Protocol | TCP | TCP |
| Destination Port Range | `80` | `443` |

按「Add Ingress Rules」。

**做對會看到**：清單裡多了兩條目的埠為 80、443 的規則（原本已經有一條 22，是 SSH 用的，不要刪）。

> 新版主控台可能把這裡放在「Networking」→「Virtual cloud networks」→ 你的 VCN →「Security」分頁，內容相同。

---

## 4. 從自己的電腦連進主機（SSH）

**Windows（Windows 10／11 內建，不用另外裝軟體）**：
1. 按開始 → 輸入「PowerShell」→ 開啟。
2. 輸入下面這行（把路徑換成你下載的金鑰位置，IP 換成你的主機 IP）：
   ```powershell
   ssh -i "$HOME\Downloads\ssh-key-2026-12-09.key" ubuntu@140.238.1.2
   ```
3. 第一次會問 `Are you sure you want to continue connecting (yes/no)?`，輸入 `yes` 按 Enter。

**Mac**：
1. 打開「終端機」（Terminal）。
2. 輸入：
   ```bash
   chmod 600 ~/Downloads/ssh-key-2026-12-09.key
   ssh -i ~/Downloads/ssh-key-2026-12-09.key ubuntu@140.238.1.2
   ```
3. 一樣輸入 `yes`。

**做對會看到**：畫面最後一行出現 `ubuntu@trading-intel:~$`，代表你已經在主機裡面了。之後的指令都在這個視窗輸入。

**出錯會看到**：
- `Permission denied (publickey)`：金鑰檔路徑錯了，或使用者名稱不是 `ubuntu`。
- Windows 出現 `UNPROTECTED PRIVATE KEY FILE`：在 PowerShell 執行下面兩行後重試：
  ```powershell
  icacls "$HOME\Downloads\ssh-key-2026-12-09.key" /inheritance:r
  icacls "$HOME\Downloads\ssh-key-2026-12-09.key" /grant:r "$($env:USERNAME):(R)"
  ```
- `Connection timed out`：IP 打錯，或主機還沒變成 RUNNING。

---

## 5. 在主機上安裝 Docker、打開主機防火牆

以下指令逐段複製、貼上、按 Enter（在 PowerShell／終端機按滑鼠右鍵即可貼上）。

**5-1 先加 2 GB swap（虛擬記憶體）** — E2.1.Micro 只有 1 GB 記憶體，**這一步一定要做**，否則更新系統或建置時可能因記憶體不足而卡住。
```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
free -h
```
**做對會看到**：最後的表格中，Swap 那一列的 total 是 `2.0Gi`。

**出錯會看到**：`fallocate: fallocate failed: Text file busy`，代表已經加過了，可以略過這一步。

**5-2 更新系統並安裝 Docker**
```bash
sudo apt-get update && sudo apt-get -y upgrade
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu
```
做完後輸入 `exit` 登出，再用第 4 步的指令重新連進來（讓權限生效）。若不想重新登入，之後的 `docker` 指令前面加 `sudo` 也可以。

**做對會看到**：重新連線後輸入 `docker version`，會顯示 Client 與 Server 兩段版本資訊，沒有 `permission denied`。

**5-3 打開主機防火牆的 80、443**（Oracle 的 Ubuntu 映像檔預設擋住這兩個埠）
```bash
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo apt-get install -y iptables-persistent
sudo netfilter-persistent save
```
安裝 `iptables-persistent` 時如果跳出藍色畫面問要不要儲存目前規則，選 **Yes**。

---

## 6. 下載本專案、設定網址

**6-1 下載程式**
```bash
git clone https://github.com/laserbobo/555555.git trading-intel
cd trading-intel
```
> 在 v0.2.0 的 Pull Request 合併之前，請改用：
> `git clone -b claude/project-thread-8z83dc https://github.com/laserbobo/555555.git trading-intel`

**6-2 檢查這台主機連得到哪些交易所**（上線前先確認）
```bash
bash scripts/check-sources.sh
```
**做對會看到**：每個交易所列出 BTC、黃金、原油三行，每個市場至少有一家顯示「✅ 可用」。

**出錯會看到**：
- 某一家全部「❌ 被拒（HTTP 451／403）」：該交易所封鎖這個地區的機房 IP。不用處理，系統會自動改用可用的那家；也可以在第 6-4 步的 `.env` 把可用的放前面，例如 `DATA_SOURCES=okx,binance,bybit`。
- 某個市場（例如原油）三家都不是「✅ 可用」：把結果貼給我，我再找其他資料來源。
- 全部「❌ 連不上」：主機連不到外網，檢查 VCN 是否有 Internet Gateway。

> 日本區域的注意事項：Bybit 已宣布停止服務日本用戶，可能封鎖日本 IP，所以排在最後；幣安與 OKX 在日本機房的情況以這個檢查結果為準。

**6-3 決定網址（三選一）**

| 選項 | 費用 | 需要註冊 | 網址範例 | 適合 |
|------|------|----------|----------|------|
| A. sslip.io | 免費 | 不用 | `https://140-238-1-2.sslip.io` | 最快上線，建議先用這個 |
| B. DuckDNS | 免費 | 要（用 Google／GitHub 帳號登入） | `https://mytrading.duckdns.org` | 想要好記一點的免費網址 |
| C. 自己的網域 | 每年約數百元台幣 | 要買網域 | `https://trade.你的網域.com` | 長期正式使用 |

- **A. sslip.io**：把 IP 的點換成減號，後面加 `.sslip.io`。例如 IP 是 `140.238.1.2`，網址就是 `140-238-1-2.sslip.io`。不用任何設定。
- **B. DuckDNS**：到 <https://www.duckdns.org> 登入，建立一個子網域，在「current ip」填你的主機 IP，按「update ip」。
- **C. 自己的網域**：到網域商的 DNS 設定新增一筆 **A 記錄**，名稱填 `trade`（或 `@`），值填主機 IP，等幾分鐘生效。

**6-4 建立設定檔**
```bash
cp .env.example .env
nano .env
```
在編輯器裡修改這兩行（以 sslip.io 為例）：
```
SITE_ADDRESS=140-238-1-2.sslip.io
PUBLIC_URL=https://140-238-1-2.sslip.io
```
按 `Ctrl + O`、`Enter` 存檔，再按 `Ctrl + X` 離開。

> `.env` 只存在這台主機上，不會上傳到 GitHub。若之後要開 Telegram 播報，bot token 也只放在這裡。

---

## 7. 啟動，取得 HTTPS 網址

```bash
docker compose --profile https up -d --build
```
第一次會花 3–8 分鐘下載與建置（E2.1.Micro 較慢，屬正常）。建置只安裝 3 個小套件，加上第 5-1 步的 swap，1 GB 記憶體足夠。

> 記憶體用量：網頁服務約 80–150 MB（上限設 384 MB），Caddy 約 20–40 MB（上限 128 MB），兩者合計遠低於 1 GB。

**做對會看到**：
1. 最後出現 `Container trading-intel-app-1 Started` 與 `Container trading-intel-caddy-1 Started`。
2. 輸入 `docker compose ps`，兩個服務的狀態都是 `Up`（app 在一兩分鐘後會顯示 `healthy`）。
3. 在自己電腦的瀏覽器打開 `https://140-238-1-2.sslip.io`（換成你的網址），網址列有鎖頭圖示，畫面出現「交易情報站」。
4. 第一次啟動需要幾分鐘下載歷史 K 線。每個市場卡片會顯示「來源 binance」（或 okx、bybit）與「正常」。

**出錯會看到**：
- 瀏覽器顯示「無法連上這個網站」：第 3 步或第 5-2 步的 80／443 沒打開。查看憑證申請紀錄：`docker compose logs caddy | tail -30`，若看到 `timeout` 或 `connection refused` 就是埠沒開。
- Caddy 紀錄出現 `too many certificates`／`rateLimited`：sslip.io 共用 Let's Encrypt 額度，偶爾會被限流。過幾小時再試，或改用選項 B／C。
- 市場卡片顯示「所有來源都無法取得」，下面列出每個來源的錯誤：
  - 有 `HTTP 451` 或 `HTTP 403`：該交易所拒絕這個地區的 IP。只要有一個來源可用就會自動改用；全部都被拒的話，需要換一個地區的主機。
  - 都是「連線失敗」：主機無法連外網，檢查 VCN 是否有 Internet Gateway（用預設精靈建立的都會有）。
- 某些市場顯示「資料累積中」：代表該合約的歷史還不夠長（策略需要約 700 根 4 小時 K 線），會自動繼續累積，不影響其他市場。

**自動重啟**：主機重開機或程式當掉時，Docker 會自動重新啟動服務（`restart: unless-stopped`），不需要人工處理。

---

## 8. 日常維護

> 建議開啟自動更新，之後就不用手動更新：見 [autoupdate.md](autoupdate.md)。

| 想做的事 | 指令（先 `cd ~/trading-intel`） |
|----------|------|
| 看服務狀態 | `docker compose ps` |
| 看最近紀錄 | `docker compose logs --tail 50 app` |
| 健康檢查 | `curl -s localhost:8000/api/health`（`"ok":true` 代表最近有成功掃描） |
| 更新到最新版 | `sudo bash scripts/backup.sh && git pull && sudo docker compose --profile https up -d --build` |
| 停止 | `docker compose --profile https down`（資料保留在 Docker volume `app_data`） |
| 備份資料 | `sudo bash scripts/backup.sh`（資料庫＋.env，存到 `~/trading-intel-backups/`） |
| 還原資料 | `sudo bash scripts/restore.sh <備份檔>`（加 `--with-env` 連 .env 一起還原） |
| 加盯其他幣 | 編輯 `.env` 的 `WATCHLIST=PEPE,WIF,…` 後 `sudo docker compose --profile https up -d` |
| 看策略驗證 | 網頁「策略驗證」區，或 `sudo docker compose exec app cat /data/backtest-report.md` |

多處修改（聊天、自己電腦、主機）的流程見 [`docs/workflow.md`](../workflow.md)。

**資料存在哪裡**：Docker volume `app_data` 裡的 `/data/app.db`（SQLite 單一檔案）。執行 `docker compose down -v` 會連資料一起刪除，等於從頭開始累積，「即時績效」的起算時間也會重設，請勿隨意加 `-v`。

---

## 回測、模擬單與信心

- **回測只在你按「執行回測」時才跑**（網頁「績效」區切到「回測」或「策略驗證」區）。還沒跑完之前，網頁不顯示任何績效數字。每次執行都記錄執行編號、資料來源（交易所真實歷史 K 線）、期間、市場與成本假設。程式更新後舊結果自動作廢。
- **驗證「通過」**：扣成本後，前 70% 平均賺錢、後 30% 平均賺錢且扣掉一個標準誤仍為正、全期合計賺錢，且樣本夠。
- **模擬單規則**：策略在已完成的回測中「通過」＋訊號為 A 或 B 級＋不是雷達自動加入的幣，才自動開模擬單、算進損益。其他訊號列為「觀察」，只追蹤結果不算損益。可用 `.env` 的 `PAPER_GRADES`、`PAPER_REQUIRE_VALIDATED`、`PAPER_RADAR` 調整。
- **信心**＝8 項檢查通過幾項（訊號詳情裡逐項打勾）：①策略驗證通過 ②趨勢一致 ③在關鍵位 ④日線方向一致 ⑤報酬風險比 ≥ 1:1.5 ⑥訊號 K 線成交量 ≥ 20 根均量 ⑦流動性合格（固定或自選標的） ⑧資料即時（收盤後 15 分鐘內偵測）。7–8 項＝高、5–6 項＝中、4 項以下＝低。

## 通知

**預設只用網頁通知**：網頁右上角 🔔 只列出 A／B／C 級的即時訊號（有未讀數字），同一則只通知一次。資金異動預設不通知（在「資金異動」區與小幣雷達頁照樣看得到），想要可勾「也通知資金異動」。在通知面板勾「瀏覽器通知」「提示音」，以及要收哪些等級的訊號（預設 A、B 開、C 關；A＝趨勢一致且在關鍵位，B＝其中一項不符、標「B 級・觀察」，C＝兩項都不符），開著網頁時有新通知就會跳出／響一聲（設定存在你自己的瀏覽器，不需要任何金鑰）。網頁頂端會顯示每個通知管道目前是開還是關。

## 開啟 Telegram 開單通知（v0.4.75）

1. 在 Telegram 搜尋 `@BotFather` → 傳 `/newbot` → 照提示取名字、取帳號（要以 `bot` 結尾）→ 它會回一串 token（像 `123456:ABC...`）。**token 只放主機的 .env，不要貼到聊天或 git。**
2. 在 Telegram 打開你剛建的 bot，按「開始」（或隨便傳一句話）。
3. SSH 進主機，編輯 `.env`：`cd ~/trading-intel && nano .env`，改成：
   ```
   ALERTS_ENABLED=1
   TELEGRAM_BOT_TOKEN=你的token
   PUBLIC_URL=https://168-110-2-184.sslip.io
   ```
   存檔（Ctrl+O、Enter、Ctrl+X），套用：`sudo docker compose --profile https up -d`
4. 查 chat id：`sudo docker compose exec app python -m app.alerts --chat-id`，會印出 `TELEGRAM_CHAT_ID=數字`，把這一行加進 `.env`，再跑一次 `sudo docker compose --profile https up -d`。
5. 測試：`sudo docker compose exec app python -m app.alerts --test --sample`。Telegram 會收到一則「測試訊息」和一則用最近一筆開單訊號做的「範例」；網頁頂端 Telegram 會顯示「開」。

推送規則：只推「開模擬單」的即時訊號，和網頁模擬持倉同一套規則（止損 >10% 不算訊號、遲到不開單、超級趨勢要 1H 確認且評分 ≥ 90），每則只送一次、不重送；開單訊號不受每小時上限。資金異動預設不推（`ALERT_FLOWS=1` 才推，受 `TELEGRAM_MAX_PER_HOUR` 限制）。要關掉就把 `ALERTS_ENABLED=0` 再 `up -d`。

出場通知（v0.4.76）：開單有推到 Telegram 的單，TP1 到價推一則（部分出場、止損移到進場價），最終出場（止盈、止損、保本、到期、規則出場）再推一則，含進出場價與扣成本後的損益 U／%。每筆各只推一次，不受每小時上限。
