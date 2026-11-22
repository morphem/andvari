#!/usr/bin/env bash
# Import agent usage from the mini PC mini-pc (fallback machine) into Andvari.
# Copies its Claude Code logs and OpenCode database over ssh, keeps only Claude
# messages that are not already in the lab logs (sessions were copied to the lab
# on 2026-11-16), runs ccusage, and pushes the rows as machine "mini-pc".
# Idempotent: run it again after a fallback session on X1. Run it from the lab.
set -euo pipefail
cd "$(dirname "$0")/.."
D="${ANDVARI_IMPORT_DIR:-$HOME/.local/share/andvari/import/mini-pc}"
mkdir -p "$D/claude" "$D/opencode" "$D/codex-none"
# X1's ssh shell is PowerShell; the tar stream through wsl is byte-safe (checked 2026-11-22).
ssh x1 'wsl -e bash -c "tar -C ~/.claude -cf - projects"' | tar -C "$D/claude" -xf -
ssh x1 'wsl -e bash -c "tar -C ~/.local/share/opencode -cf - opencode.db opencode.db-wal opencode.db-shm"' \
  | tar -C "$D/opencode" -xf -
rm -rf "$D/only"
uv run python -I tools/claude_only_new.py "$D/claude/projects" "$D/only"
export CODEX_HOME="$D/codex-none" OPENCODE_DATA_DIR="$D/opencode"
CLAUDE_CONFIG_DIR="$D/only" ccusage claude daily --json -z Europe/Warsaw > "$D/claude.json"
ccusage opencode daily --json -z Europe/Warsaw > "$D/opencode.json"
ssh docker-host cat /mnt/user/appdata/andvari/secrets/ingest_key \
  | uv run python tools/push_rows.py mini-pc claude="$D/claude.json" opencode="$D/opencode.json"
