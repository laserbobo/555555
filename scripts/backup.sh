#!/usr/bin/env bash
# 備份主機資料：資料庫（訊號、K 線、回測、資金異動）＋ .env（含機密，只存在主機上）。
# 用法（在 ~/trading-intel 執行）：sudo bash scripts/backup.sh
# 結果：~/trading-intel-backups/backup-YYYYmmdd-HHMMSS.tar.gz（只保留最近 14 份，權限 600）
set -euo pipefail
cd "$(dirname "$0")/.."
OWNER="${SUDO_USER:-$(id -un)}"
OWNER_HOME=$(getent passwd "$OWNER" | cut -d: -f6)
DEST="${BACKUP_DIR:-$OWNER_HOME/trading-intel-backups}"
STAMP=$(date +%Y%m%d-%H%M%S)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$DEST"

# 用 SQLite 線上備份（服務不用停，也不會拿到寫到一半的檔案）
docker compose exec -T app python -c "
import sqlite3
src = sqlite3.connect('/data/app.db'); dst = sqlite3.connect('/data/backup-tmp.db')
src.backup(dst); dst.close(); src.close()"
docker compose cp app:/data/backup-tmp.db "$TMP/app.db"
docker compose exec -T app rm -f /data/backup-tmp.db
docker compose cp app:/data/backtest-report.md "$TMP/backtest-report.md" 2>/dev/null || true
[ -f .env ] && cp .env "$TMP/.env"
git rev-parse HEAD > "$TMP/git-commit.txt" 2>/dev/null || true

OUT="$DEST/backup-$STAMP.tar.gz"
tar -czf "$OUT" -C "$TMP" .
chmod 600 "$OUT"
chown -R "$OWNER" "$DEST" 2>/dev/null || true
ls -1t "$DEST"/backup-*.tar.gz | tail -n +15 | xargs -r rm -f
echo "✅ 已備份：$OUT（$(du -h "$OUT" | cut -f1)）"
echo "   想再保險一點，可下載到自己電腦：scp ubuntu@<主機IP>:$OUT ."
