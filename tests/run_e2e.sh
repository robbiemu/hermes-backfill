#!/usr/bin/env bash
# End-to-end test against a real Hermes install with Holographic.
# Use a throwaway HERMES_HOME, never your real one:
#   export HERMES_HOME=/tmp/backfill-test-home
#   hermes plugins install holographic --yes-deps --enable
#   hermes config set plugins.hermes-memory-store.auto_extract true
#   cp -r <this repo> "$HERMES_HOME/plugins/backfill" && hermes plugins enable backfill
#   bash tests/run_e2e.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
case "${HERMES_HOME:-}" in ""|"$HOME/.hermes") echo "Set HERMES_HOME to a throwaway folder first."; exit 2;; esac
python "$here/seed_sessions.py"
sum_before=$(sha256sum "$HERMES_HOME/state.db" | cut -c1-16)
hermes backfill check --questions "$here/questions.json" --label before | tail -1
hermes backfill --dry-run
hermes backfill --limit 2 --yes
hermes backfill --yes
rerun=$(hermes backfill --yes)  # captured: grep -q on a live pipe would cut hermes off mid-write
case "$rerun" in *"Nothing to import"*) echo "PASS no double import" ;; *) echo "FAIL rerun imported again"; exit 1 ;; esac
out=$(hermes backfill check --label after)
echo "$out" | tail -2
echo "$out" | grep -q "Recall (after): 11/12" && echo "PASS recall 11/12 (cron session correctly skipped)"
[ "$(sha256sum "$HERMES_HOME/state.db" | cut -c1-16)" = "$sum_before" ] && echo "PASS state.db unchanged"
