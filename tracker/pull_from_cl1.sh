#!/usr/bin/env bash
# Copy the one-off scrape's results from cl1 back to this Mac, so the control
# centre (group log, recover/remove) sees seats processed on cl1. cl1 is the
# source of truth while the one-off runs: this overwrites the Mac's uk/output
# and uk/data with cl1's copies (no deletes). Don't run the pipeline on the
# Mac in between without merging first.
set -euo pipefail
cd "$(dirname "$0")/.."
R=cl1:libby/libby-search-setup-charlotte
rsync -a "$R/uk/output/" uk/output/
rsync -a --exclude local_chrome_profile "$R/uk/data/" uk/data/
echo "pulled uk/output and uk/data from $R"
