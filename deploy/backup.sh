#!/usr/bin/env bash
# Automated daily backup for Electrofuse (SQLite DB + private_storage + public thumbnails)
# Install via crontab:  0 3 * * * /var/www/electrofuse/deploy/backup.sh >> /var/log/electrofuse/backup.log 2>&1

set -euo pipefail

APP_DIR="/var/www/electrofuse"
BACKUP_DIR="${APP_DIR}/instance/backups"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
KEEP_DAYS=14

mkdir -p "${BACKUP_DIR}"

# 1. Safe online SQLite backup (handles WAL mode cleanly without corruption)
sqlite3 "${APP_DIR}/instance/electrofuse.db" ".backup '${BACKUP_DIR}/electrofuse_${TIMESTAMP}.db'"

# 2. Archive private project resources, payment screenshots, QR, and thumbnails
tar -czf "${BACKUP_DIR}/storage_${TIMESTAMP}.tar.gz" \
    -C "${APP_DIR}" \
    private_storage \
    app/static/uploads

# 3. Rotate old backups
find "${BACKUP_DIR}" -type f -name "electrofuse_*.db" -mtime "+${KEEP_DAYS}" -delete
find "${BACKUP_DIR}" -type f -name "storage_*.tar.gz" -mtime "+${KEEP_DAYS}" -delete

echo "[$(date -Is)] Electrofuse backup completed: ${TIMESTAMP}"
