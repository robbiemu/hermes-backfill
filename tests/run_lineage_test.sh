#!/usr/bin/env bash
# Compressed conversations, /branch copies and tool calls: every exchange is sent exactly once, across runs.
# Same throwaway HERMES_HOME setup as run_e2e.sh (Holographic with auto_extract on, Backfill enabled).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
case "${HERMES_HOME:-}" in ""|"$HOME/.hermes") echo "Set HERMES_HOME to a throwaway folder first."; exit 2;; esac
python "$here/seed_lineage.py"

plan=$(hermes backfill --dry-run)
echo "$plan" | grep -E "Sessions to import|Turns to send|Skipped"
case "$plan" in *"Turns to send:      6"*) echo "PASS 6 distinct turns planned (8 stored)" ;; *) echo "FAIL"; exit 1 ;; esac

hermes backfill --yes --limit 1 >/dev/null   # the compressed conversation first
second=$(hermes backfill --yes)              # then the branch, in a separate run
case "$second" in *"1 copied turns"*"1 turn(s)"*) echo "PASS branch copy skipped in a later run" ;; *) echo "$second"; echo "FAIL"; exit 1 ;; esac

rerun=$(hermes backfill --dry-run)
case "$rerun" in *"Nothing to import"*) echo "PASS nothing left" ;; *) echo "FAIL"; exit 1 ;; esac
