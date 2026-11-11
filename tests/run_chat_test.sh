#!/usr/bin/env bash
# Live chat test: ask Hermes about the user before and after Backfill, with a real model.
#
# Needs a throwaway HERMES_HOME on a Linux filesystem (Hermes refuses a world-writable home, so
# NTFS/exFAT mounts do not work), with:
#   hermes plugins install holographic --yes-deps --enable
#   hermes config set memory.provider holographic
#   hermes config set plugins.hermes-memory-store.auto_extract true
#   backfill copied into $HERMES_HOME/plugins/backfill and `hermes plugins enable backfill`
#   a model, e.g. a free local one:
#     OLLAMA_HOST=127.0.0.1:11435 OLLAMA_CONTEXT_LENGTH=65536 ollama serve
#     hermes config set model.provider custom
#     hermes config set model.base_url http://127.0.0.1:11435/v1
#     hermes config set model.default qwen3.5:4b
set -euo pipefail

if [ -z "${HERMES_HOME:-}" ] || [ "$HERMES_HOME" = "$HOME/.hermes" ]; then
  echo "Refusing: set HERMES_HOME to a throwaway folder, never your real ~/.hermes" >&2
  exit 1
fi
HERE="$(cd "$(dirname "$0")" && pwd)"
Q="From what you remember about me: which editor do I use for coding, and what is my favorite language? If you don't know, say you don't know. One line."
ask() {  # memory tools only: no terminal, files or session_search, so the answer can only come from memory
  local out
  out="$(timeout 600 hermes chat -Q --oneshot -t memory --reasoning none -q "$1" 2>&1)" || true
  printf '%s\n' "${out%%$'\n'*}"  # first line: the reply (the session id follows)
}

python "$HERE/seed_sessions.py"

echo "== before Backfill"
before="$(ask "$Q")"; echo "$before"

echo "== import while the chat's gateway is still running"
if hermes backfill --yes >/dev/null 2>&1; then echo "FAIL import ran with a gateway up"; exit 1; fi
echo "PASS refused while the gateway runs"
hermes gateway stop >/dev/null 2>&1 || true

echo "== import"
hermes backfill --yes | tail -1

echo "== after Backfill (new chat)"
after="$(ask "$Q")"; echo "$after"
echo "$after" | grep -qi "neovim" && echo "PASS editor recalled" || echo "MISS editor"
echo "$after" | grep -qi "rust" && echo "PASS language recalled" || echo "MISS language"

hermes gateway stop >/dev/null 2>&1 || true
echo "== the chat after the import is not sent again"
dry="$(hermes backfill --dry-run)"
echo "$dry" | grep "Skipped"
case "$dry" in *"saw them live"*) echo "PASS live session skipped" ;; *) echo "FAIL"; exit 1 ;; esac
