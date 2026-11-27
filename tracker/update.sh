#!/usr/bin/env bash
# Rebuild and deploy the one-off-scrape tracker (https://one-off-scrape.pages.dev).
#   tracker/update.sh           build + deploy (hourly launchd job)
#   tracker/update.sh --daily   first prep the next 30 unprepped seats (OpenRouter)
#                               and sync + process newly scraped ones (OpenRouter),
#                               then build, archive to gs://cl-fb-ingest/libby/dec2026/,
#                               deploy (daily launchd job)
# Never promotes anything to Clacton-etc/groups/ (no Data365 spend).
set -uo pipefail
cd "$(dirname "$0")/.."
export PATH="/opt/miniconda3/bin:/usr/local/bin:/usr/bin:/bin:$PATH"   # launchd's PATH is bare; miniconda = the pipeline's python
export CLOUDFLARE_ACCOUNT_ID=7e01cfb7a22c58237cf50fffdf0b6a4f          # Campaign Lab
# Per-machine overrides (e.g. on cl1: venv/node PATH, CLOUDFLARE_API_TOKEN,
# CL_GCS_CONFIG, CLACTON_INPUTS_DIR). Gitignored; absent on the Mac.
[[ -f tracker/local.env ]] && source tracker/local.env

LOCK=tracker/.update.lock
find "$LOCK" -maxdepth 0 -mmin +360 -exec rmdir {} \; 2>/dev/null   # stale lock from a killed run
mkdir "$LOCK" 2>/dev/null || { echo "$(date '+%F %T') another update is running — skipping"; exit 0; }
trap 'rmdir "$LOCK"' EXIT

echo "=== $(date '+%F %T') update ${1:-}"
if [[ "${1:-}" == "--daily" ]]; then
    python3 tracker/build.py || exit 1          # refreshes to_prep.txt / to_sync.txt
    [[ -s tracker/to_prep.txt ]] && ./batch_pipeline.sh prep --file tracker/to_prep.txt
    [[ -s tracker/to_sync.txt ]] && ./batch_pipeline.sh sync --file tracker/to_sync.txt
fi
python3 tracker/build.py || exit 1
[[ "${1:-}" == "--daily" ]] && python3 tracker/archive.py   # gs://cl-fb-ingest/libby/dec2026/
(cd tracker && npx --yes wrangler@3 pages deploy site --project-name one-off-scrape --branch main --commit-dirty=true 2>&1 | tail -1)   # from tracker/ so functions/ (password) deploys
