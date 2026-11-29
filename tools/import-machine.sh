#!/usr/bin/env bash
# Import agent usage from a second machine over ssh into Andvari.
# Copies its Claude Code logs and OpenCode database, keeps only Claude messages that are not
# already in the main logs, runs ccusage, and pushes the rows. The remote shell here is WSL;
# adapt the ssh commands to your machine.
# Idempotent: run it again after a session on the second machine.
set -euo pipefail
cd "$(dirname "$0")/.."
REMOTE="${REMOTE:-second-machine}"
ANDVARI_SERVER="${ANDVARI_SERVER:-docker-host}"
D="${ANDVARI_IMPORT_DIR:-$HOME/.local/share/andvari/import/second-machine}"
mkdir -p "$D/claude" "$D/opencode" "$D/codex-none"
ssh "$REMOTE" 'wsl -e bash -c "tar -C ~/.claude -cf - projects"' | tar -C "$D/claude" -xf -
ssh "$REMOTE" 'wsl -e bash -c "tar -C ~/.local/share/opencode -cf - opencode.db opencode.db-wal opencode.db-shm"' \
  | tar -C "$D/opencode" -xf -
rm -rf "$D/only"
uv run python -I tools/claude_only_new.py "$D/claude/projects" "$D/only"
export CODEX_HOME="$D/codex-none" OPENCODE_DATA_DIR="$D/opencode"
CLAUDE_CONFIG_DIR="$D/only" ccusage claude daily --json -z Europe/Warsaw > "$D/claude.json"
ccusage opencode daily --json -z Europe/Warsaw > "$D/opencode.json"
ssh "$ANDVARI_SERVER" cat /mnt/user/appdata/andvari/secrets/ingest_key \
  | uv run python tools/push_rows.py second-machine claude="$D/claude.json" opencode="$D/opencode.json"
