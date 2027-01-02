#!/usr/bin/env bash
# 從備份還原資料庫（會覆蓋目前資料庫；還原前會先自動備份一次目前狀態）。
# 用法：sudo bash scripts/restore.sh ~/trading-intel-backups/backup-YYYYmmdd-HHMMSS.tar.gz [--with-env]
#   --with-env：一併還原 .env（例如換新主機時）。預設不動目前的 .env。
set -euo pipefail
cd "$(dirname "$0")/.."
FILE="${1:?請指定備份檔}"
WITH_ENV="${2:-}"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
tar -xzf "$FILE" -C "$TMP"
[ -f "$TMP/app.db" ] || { echo "❌ 備份檔裡沒有 app.db"; exit 1; }

if docker compose ps --status running app 2>/dev/null | grep -q app; then
  echo "→ 先備份目前狀態"; bash scripts/backup.sh
fi
if [ "$WITH_ENV" = "--with-env" ] && [ -f "$TMP/.env" ]; then
  cp "$TMP/.env" .env && chmod 600 .env && echo "→ 已還原 .env"
fi

chmod 755 "$TMP"; chmod 644 "$TMP/app.db"
docker compose stop app
docker compose run --rm --no-deps -v "$TMP:/restore:ro" --entrypoint sh app -c \
  "cp /restore/app.db /data/app.db && rm -f /data/app.db-wal /data/app.db-shm"
docker compose up -d app
echo "✅ 已還原 $FILE，約 1 分鐘後可用：curl -s localhost:8000/api/health"
