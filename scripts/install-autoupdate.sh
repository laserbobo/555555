#!/usr/bin/env bash
# 安裝／管理自動更新（在主機上，於 ~/trading-intel 執行）
#
#   sudo bash scripts/install-autoupdate.sh                 安裝並開啟（每 5 分鐘檢查一次）
#   sudo bash scripts/install-autoupdate.sh --interval 10   改成每 10 分鐘
#   sudo bash scripts/install-autoupdate.sh off             關閉
#   sudo bash scripts/install-autoupdate.sh on              重新開啟
#   sudo bash scripts/install-autoupdate.sh now             立刻檢查並更新一次
#   sudo bash scripts/install-autoupdate.sh status          看狀態與最近紀錄
#   sudo bash scripts/install-autoupdate.sh branch main     改追蹤其他分支（例如 PR 合併後改 main）
#
# 不需要任何密碼或金鑰：只會從 GitHub 讀取公開的程式更新。
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "請用 sudo 執行：sudo bash $0 $*"; exit 1; }
cd "$(dirname "$0")/.."
REPO_DIR=$(pwd)
CONF=/etc/trading-intel-autoupdate.conf
UNIT=trading-intel-autoupdate
LOG=/var/log/trading-intel-autoupdate.log

write_units() {
  local interval="$1"
  cat >/etc/systemd/system/$UNIT.service <<EOF
[Unit]
Description=Trading Intel 自動更新（有新版才更新，失敗自動退回）
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash $REPO_DIR/scripts/autoupdate.sh
Nice=10
TimeoutStartSec=30min
EOF
  cat >/etc/systemd/system/$UNIT.timer <<EOF
[Unit]
Description=每 ${interval} 分鐘檢查一次程式更新

[Timer]
OnBootSec=3min
OnUnitActiveSec=${interval}min
RandomizedDelaySec=30
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
}

set_conf() {  # $1 key $2 value
  touch "$CONF"
  if grep -q "^$1=" "$CONF"; then sed -i "s|^$1=.*|$1=\"$2\"|" "$CONF"; else echo "$1=\"$2\"" >>"$CONF"; fi
}

case "${1:-install}" in
  off)
    systemctl disable --now $UNIT.timer
    echo "⏸  自動更新已關閉。重新開啟：sudo bash scripts/install-autoupdate.sh on" ;;
  on)
    systemctl enable --now $UNIT.timer
    echo "▶️  自動更新已開啟。" ;;
  now)
    echo "立刻檢查更新（有新版時需要幾分鐘）…"
    bash scripts/autoupdate.sh --now || true
    echo "--- 最近紀錄 ---"; tail -n 5 "$LOG" 2>/dev/null || true ;;
  status)
    . "$CONF" 2>/dev/null || true
    echo "追蹤分支：${BRANCH:-?}"
    echo "目前版本：$(sudo -u "$(stat -c %U "$REPO_DIR")" git -C "$REPO_DIR" log -1 --format='%h %s' | cut -c1-90)"
    systemctl list-timers $UNIT.timer --no-pager | head -3
    echo "--- 最近紀錄（$LOG）---"
    tail -n 15 "$LOG" 2>/dev/null || echo "（還沒有紀錄）" ;;
  branch)
    [ -n "${2:-}" ] || { echo "用法：sudo bash scripts/install-autoupdate.sh branch main"; exit 1; }
    OWNER=$(stat -c %U "$REPO_DIR")
    sudo -u "$OWNER" -H git fetch --quiet origin "$2" || { echo "找不到分支 $2"; exit 1; }
    set_conf BRANCH "$2"
    echo "已改為追蹤分支 $2，立刻更新一次…"
    systemctl start $UNIT.service --no-block
    echo "幾分鐘後用 status 查看結果。" ;;
  install|--interval)
    INTERVAL=5
    [ "${1:-}" = "--interval" ] && INTERVAL="${2:-5}"
    [ "${2:-}" = "--interval" ] && INTERVAL="${3:-5}"
    case "$INTERVAL" in ''|*[!0-9]*) echo "間隔要是分鐘數字"; exit 1 ;; esac
    OWNER=$(stat -c %U "$REPO_DIR")
    BR=$(sudo -u "$OWNER" -H git rev-parse --abbrev-ref HEAD)
    set_conf REPO_DIR "$REPO_DIR"
    set_conf OWNER "$OWNER"
    grep -q "^BRANCH=" "$CONF" 2>/dev/null || set_conf BRANCH "$BR"
    command -v curl >/dev/null || apt-get install -y curl >/dev/null
    touch "$LOG"
    # 紀錄檔自動輪替，避免塞滿硬碟
    cat >/etc/logrotate.d/$UNIT <<EOF
$LOG {
  weekly
  rotate 8
  compress
  missingok
  notifempty
}
EOF
    write_units "$INTERVAL"
    systemctl enable --now $UNIT.timer
    . "$CONF"
    echo "✅ 自動更新已安裝：每 ${INTERVAL} 分鐘檢查分支 ${BRANCH}，有新版才更新。"
    echo "   回測執行中會延後；更新失敗會自動退回上一版。網頁標題下方會顯示版本與上次更新時間。"
    echo "   看狀態：sudo bash scripts/install-autoupdate.sh status"
    echo "   關閉：  sudo bash scripts/install-autoupdate.sh off"
    echo ""
    echo "現在先用最新版重新建置一次（約 2–5 分鐘）…"
    bash scripts/autoupdate.sh --rebuild || echo "⚠️ 這次建置沒有成功，詳情：sudo bash scripts/install-autoupdate.sh status" ;;
  *)
    sed -n 2,12p "$0"; exit 1 ;;
esac
