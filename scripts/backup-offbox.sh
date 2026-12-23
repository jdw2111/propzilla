#!/usr/bin/env bash
# Nightly encrypted off-box backup for Propzilla (pzil)
set -euo pipefail

APP_DIR="${PZIL_APP_DIR:-.}"
BACKUP_DIR="/var/backups/pzil"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

source "${APP_DIR}/.env"
mkdir -p "${BACKUP_DIR}"

DUMP_FILE="${BACKUP_DIR}/pzil-${STAMP}.dump"
ENC_FILE="${DUMP_FILE}.age"

# Dump ops, zoning, rule_atlas, identity, and core schemas (excluding raw bulk staging on disk)
docker exec pzil-postgres pg_dump -U "${POSTGRES_USER:-pzil_admin}" -d "${POSTGRES_DB:-pzil}" \
  --format=custom --compress=6 > "${DUMP_FILE}"

if [[ -n "${BACKUP_AGE_RECIPIENT:-}" ]]; then
  age -r "${BACKUP_AGE_RECIPIENT}" -o "${ENC_FILE}" "${DUMP_FILE}"
  rm -f "${DUMP_FILE}"
  if [[ -n "${BACKUP_RCLONE_REMOTE:-}" ]]; then
    rclone copy "${ENC_FILE}" "${BACKUP_RCLONE_REMOTE}/pg/"
  fi
fi

# Retain last 7 days locally
find "${BACKUP_DIR}" -type f -mtime +7 -delete
echo "[$(date -u +%FT%TZ)] pzil backup completed: ${STAMP}"
