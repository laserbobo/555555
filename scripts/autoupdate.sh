#!/usr/bin/env bash
# 自動更新（由 systemd 計時器每幾分鐘執行一次；也可手動：sudo bash scripts/autoupdate.sh --now）
#
# 流程：git fetch → 沒有新版就結束 → 有新版時：
#   回測執行中 → 延後到下一輪；記憶體不足 → 延後；這個新版之前更新失敗過 → 跳過，等更新的版本
#   → 先備份資料庫 → 記住目前版本與映像 → git 快轉到新版 → 低優先權建置 → 重啟
#   → 檢查健康狀態（最多 3 分鐘）→ 不健康就退回上一版（程式＋映像）並記錄
# 紀錄：/var/log/trading-intel-autoupdate.log（也可用 journalctl -u trading-intel-autoupdate）
# 狀態：/var/lib/trading-intel/deploy.json，並複製到容器 /data/deploy-status.json 讓網頁顯示
#
# 整個流程包在 main() 裡：git pull 會改到這個檔案本身，bash 要先完整讀進來再執行才安全。

main() {
  set -uo pipefail
  CONF=/etc/trading-intel-autoupdate.conf
  [ -f "$CONF" ] && . "$CONF"
  REPO_DIR="${REPO_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
  BRANCH="${BRANCH:-claude/project-thread-8z83dc}"
  OWNER="${OWNER:-$(stat -c %U "$REPO_DIR")}"
  LOG=/var/log/trading-intel-autoupdate.log
  STATE_DIR=/var/lib/trading-intel
  STATE="$STATE_DIR/deploy.json"
  IMAGE=trading-intel-app
  MIN_FREE_MB="${MIN_FREE_MB:-400}"
  HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/api/health}"
  mkdir -p "$STATE_DIR"

  exec 9>/run/trading-intel-autoupdate.lock
  flock -n 9 || { echo "另一個更新正在進行，略過"; return 0; }

  cd "$REPO_DIR" || { log "找不到專案資料夾 $REPO_DIR"; return 1; }
  as_owner() { sudo -u "$OWNER" -H "$@"; }

  as_owner git fetch --quiet origin "$BRANCH" || { log "git fetch 失敗（網路？），下一輪再試"; return 0; }
  CUR=$(as_owner git rev-parse HEAD)
  NEW=$(as_owner git rev-parse "origin/$BRANCH")
  if [ ! -f "$STATE" ]; then  # 剛安裝：先記下目前版本，網頁馬上能顯示
    state_event installed "$CUR" "$CUR" "自動更新已安裝"
  fi
  if [ "$CUR" = "$NEW" ] && [ "${1:-}" != "--rebuild" ]; then
    return 0  # 沒有新版：安靜結束，不寫紀錄
  fi
  if [ "$NEW" = "$(state_get bad_commit)" ] && [ "${1:-}" != "--now" ]; then
    return 0  # 這一版之前更新失敗並已退回，等下一個新版
  fi

  # 回測執行中 → 延後
  if curl -fsS -m 5 http://127.0.0.1:8000/api/backtest/status 2>/dev/null | grep -q '"status":"running"'; then
    log "有新版 ${NEW:0:7}，但回測正在執行，延後到下一輪"
    return 0
  fi
  # 記憶體（含 swap）不足 → 延後
  FREE_MB=$(awk '/MemAvailable/{a=$2}/SwapFree/{s=$2}END{print int((a+s)/1024)}' /proc/meminfo)
  if [ "$FREE_MB" -lt "$MIN_FREE_MB" ]; then
    log "有新版 ${NEW:0:7}，但可用記憶體＋swap 只有 ${FREE_MB} MB（< ${MIN_FREE_MB}），延後"
    return 0
  fi

  log "開始更新 ${CUR:0:7} → ${NEW:0:7}（分支 $BRANCH）"
  SUDO_USER="$OWNER" bash scripts/backup.sh >>"$LOG" 2>&1 || log "（備份失敗，繼續更新；資料在 docker volume 裡不受影響）"

  LOCAL_BR=$(as_owner git rev-parse --abbrev-ref HEAD)
  if [ "$LOCAL_BR" != "$BRANCH" ]; then  # 改追蹤其他分支（例如 PR 合併後改 main）
    MOVE=(git checkout --quiet -B "$BRANCH" "origin/$BRANCH")
  else
    MOVE=(git merge --ff-only --quiet "origin/$BRANCH")
  fi
  if ! as_owner "${MOVE[@]}"; then
    log "❌ 無法快轉到新版（主機上的程式被手動改過？）。這次不更新。請執行：cd $REPO_DIR && git status"
    state_event failed "$CUR" "$NEW" "主機上的程式被改過，無法快轉"
    return 1
  fi
  docker image inspect "$IMAGE:latest" >/dev/null 2>&1 && docker tag "$IMAGE:latest" "$IMAGE:prev"

  export GIT_COMMIT="$NEW" BUILD_TIME="$(date -u +%s)"
  if ! nice -n 15 ionice -c3 docker compose --profile https build app >>"$LOG" 2>&1; then
    log "❌ 建置失敗，退回 ${CUR:0:7}"
    rollback "$CUR" "$NEW" "建置失敗"
    return 1
  fi
  docker compose --profile https up -d >>"$LOG" 2>&1

  if wait_healthy; then
    log "✅ 已更新到 ${NEW:0:7}（$(as_owner git log -1 --format=%s | cut -c1-80)）"
    state_event updated "$CUR" "$NEW" ""
    docker image prune -f >/dev/null 2>&1 || true
    return 0
  fi
  log "❌ 新版啟動後健康檢查失敗，退回 ${CUR:0:7}"
  docker compose logs --tail 40 app >>"$LOG" 2>&1
  rollback "$CUR" "$NEW" "新版啟動後健康檢查失敗"
  return 1
}

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" | tee -a "$LOG"; }

wait_healthy() {
  sleep 10
  for _ in $(seq 1 34); do
    curl -fsS -m 5 "$HEALTH_URL" >/dev/null 2>&1 && return 0
    sleep 5
  done
  return 1
}

rollback() {  # $1 舊版 $2 失敗的新版 $3 原因
  sudo -u "$OWNER" -H git reset --hard --quiet "$1"
  docker image inspect "$IMAGE:prev" >/dev/null 2>&1 && docker tag "$IMAGE:prev" "$IMAGE:latest"
  docker compose --profile https up -d --no-build >>"$LOG" 2>&1
  if wait_healthy; then log "已退回 ${1:0:7}，網站正常"; else log "⚠️ 退回後網站仍不正常，請查看：docker compose logs app"; fi
  state_event rolled_back "$1" "$2" "$3"
}

state_get() {
  python3 -c "import json,sys
try: print(json.load(open('$STATE')).get('$1') or '')
except Exception: print('')"
}

state_event() {  # $1 種類 $2 舊版 $3 新版 $4 說明
  python3 - "$STATE" "$1" "$2" "$3" "$4" "$BRANCH" <<'PY'
import json, sys, time
path, kind, old, new, note, branch = sys.argv[1:]
try:
    st = json.load(open(path))
except Exception:
    st = {}
now = int(time.time())
ev = {"time": now, "kind": kind, "from": old[:7], "to": new[:7], "note": note}
st["events"] = ([ev] + st.get("events", []))[:20]
st["branch"] = branch
st["last_check"] = now
if kind in ("updated", "installed"):
    st.update(commit=new[:7], updated_at=now, bad_commit="")
elif kind == "rolled_back":
    st.update(commit=old[:7], bad_commit=new, last_rollback=ev)
json.dump(st, open(path, "w"), ensure_ascii=False)
PY
  # 複製一份到容器，讓網頁標題列顯示
  docker compose exec -T app sh -c 'cat > /data/deploy-status.json' <"$STATE" 2>/dev/null || true
}

main "$@"
exit $?
