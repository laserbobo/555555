#!/usr/bin/env bash
# 自動更新（由 systemd 計時器每幾分鐘執行一次；也可手動：sudo bash scripts/autoupdate.sh --now）
#
# 流程：git fetch → 沒有新版就結束 → 有新版時：
#   回測執行中 → 延後到下一輪；記憶體不足 → 延後
#   這個新版之前失敗過 → 建置失敗的隔 30 分鐘自動重試（最多 3 輪）；啟動後不健康的跳過，等更新的版本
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
    # 這一版之前更新失敗並已退回：建置失敗（多半是網路或主機暫時問題）到時間就重試，其他等下一個新版
    RETRY_AT=$(state_get retry_at)
    if [ -z "$RETRY_AT" ] || [ "$(date +%s)" -lt "$RETRY_AT" ]; then return 0; fi
    log "上次建置失敗的 ${NEW:0:7} 自動重試"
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
  if ! build_app; then
    log "❌ 建置失敗（$BUILD_WHY），退回 ${CUR:0:7}"
    rollback "$CUR" "$NEW" "建置失敗：$BUILD_WHY" build_failed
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

free_disk_mb() { df -Pm "$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /)" 2>/dev/null | awk 'NR==2{print $4}'; }

build_app() {  # 建置，失敗隔 1 分鐘再試一次；仍失敗時把原因分類放進 BUILD_WHY
  local out rc free
  free=$(free_disk_mb)
  if [ "${free:-99999}" -lt "${MIN_DISK_MB:-2000}" ]; then
    log "磁碟只剩 ${free} MB，先清掉 docker 建置快取（不影響資料與執行中的網站）"
    docker builder prune -af >>"$LOG" 2>&1 || true
  fi
  out=$(mktemp)
  for try in 1 2; do
    nice -n 15 ionice -c3 docker compose --profile https build app >"$out" 2>&1
    rc=$?
    cat "$out" >>"$LOG"
    [ "$rc" = 0 ] && { rm -f "$out"; return 0; }
    BUILD_WHY=$(build_reason "$out" "$rc")
    log "建置第 $try 次失敗：$BUILD_WHY（磁碟剩 $(free_disk_mb) MB）"
    [ "$try" = 1 ] && sleep "${BUILD_RETRY_SEC:-60}"
  done
  rm -f "$out"
  return 1
}

build_reason() {  # $1 建置輸出 $2 結束碼
  if grep -qiE 'no space left|disk quota' "$1"; then echo "磁碟空間不足"
  elif [ "$2" = 137 ] || grep -qiE 'out of memory|cannot allocate memory|exit code: 137|signal: killed' "$1"; then echo "記憶體不足"
  elif grep -qiE 'timeout|timed out|deadline exceeded|connection (refused|reset|broken)|temporary failure|no such host|too many requests|toomanyrequests|TLS handshake|unexpected EOF|failed to resolve|50[0-9] ' "$1"; then echo "下載時網路異常"
  else echo "原因未分類，見更新紀錄"; fi
}

wait_healthy() {
  sleep 10
  for _ in $(seq 1 34); do
    curl -fsS -m 5 "$HEALTH_URL" >/dev/null 2>&1 && return 0
    sleep 5
  done
  return 1
}

rollback() {  # $1 舊版 $2 失敗的新版 $3 原因 $4 種類（build_failed＝之後自動重試）
  sudo -u "$OWNER" -H git reset --hard --quiet "$1"
  docker image inspect "$IMAGE:prev" >/dev/null 2>&1 && docker tag "$IMAGE:prev" "$IMAGE:latest"
  docker compose --profile https up -d --no-build >>"$LOG" 2>&1
  if wait_healthy; then log "已退回 ${1:0:7}，網站正常"; else log "⚠️ 退回後網站仍不正常，請查看：docker compose logs app"; fi
  state_event "${4:-rolled_back}" "$1" "$2" "$3"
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
    st.update(commit=new[:7], updated_at=now, bad_commit="", build_fails=0, retry_at="")
elif kind in ("rolled_back", "build_failed"):
    fails = (st.get("build_fails") or 0) + 1 if kind == "build_failed" and st.get("bad_commit") == new else 1
    retry = now + 1800 if kind == "build_failed" and fails < 3 else ""
    st.update(commit=old[:7], bad_commit=new, last_rollback=ev, build_fails=fails, retry_at=retry)
json.dump(st, open(path, "w"), ensure_ascii=False)
PY
  # 複製一份到容器，讓網頁標題列顯示
  docker compose exec -T app sh -c 'cat > /data/deploy-status.json' <"$STATE" 2>/dev/null || true
}

main "$@"
exit $?
