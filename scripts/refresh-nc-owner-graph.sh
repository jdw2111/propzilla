#!/usr/bin/env bash
# Monthly/Weekly Automated $0 NC Owner Knowledge Graph Refresh (run via cron)
set -euo pipefail

echo "[$(date -u +%FT%TZ)] Starting NC Owner Knowledge Graph refresh..."
docker exec pzil-worker pzil ingest-nc-tax-delinquency
docker exec pzil-worker pzil ingest-sba-loans --state NC --state-fips 37 --recent-only
docker exec pzil-worker pzil ingest-sec-form-d --state NC --state-fips 37 --quarters 4
docker exec pzil-worker pzil ingest-nc-licenses
docker exec pzil-worker pzil build-owner-graph --state-fips 37
docker exec pzil-worker pzil owner-pilot-report --state-fips 37
echo "[$(date -u +%FT%TZ)] NC Owner Knowledge Graph refresh complete."
