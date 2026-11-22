# andvari

This project is anything else. It is in the owner's lab space. Add the project's own context here (goal, stack, how to run).

- Code, comments, docs and commits in English; talk to the owner in Polish.
- Commit to git after each working step, with a clear message.
- Test static pages at https://lab.example.com/dev/andvari/ (serves `publish/`, only to the
  logged-in owner).

## Project context

Andvari is the LLM usage ledger for the lab: daily tokens and cost per source, provider and
model. Start with `README.md` (how to run, decisions) and `docs/design.md` (design, next steps).

- Stack: Python with uv, SQLite. CLI: stdlib only. Server: FastAPI + uvicorn
  (`andvari/server.py`), page `web/index.html`. Tests: `uv run pytest`.
- Deployed on docker-host as container `andvari` (README "Deployed"). Deploy with `./deploy.sh`
  (CI → GHCR `ghcr.io/morphem/andvari:latest` → backup → `update_container andvari` → smoke).
- Lab log folders are mounted read-only, one folder each. Never mount a whole home, never a
  writable lab path, never `lab-oskar` without the owner.
- The page is behind Authelia with no bypass. `POST /api/ingest` stays LAN-only (app key).
- Data: `~/.local/share/andvari/andvari.sqlite` (`ANDVARI_DB` overrides). Never commit it.
- Reader: `ccusage` (`~/.local/bin/ccusage`). Do not write own parsers for the Claude Code,
  Codex or OpenCode logs. Run ccusage calls in sequence, not in parallel.
- Keep the four token kinds apart (input, cache write, cache read, output; reasoning is a part
  of output). Money is integer micro-dollars.
- Provider and billing mode are lookup tables in `andvari/mapping.py`; change the table, not
  the logic.
- Frozen-price rule: past rows keep their cost unless tokens change; today and yesterday are
  always refreshed. Tests cover it.
- Usage data is personal: never publish it to Kvasir or any public page.
- Page changes: run the browser harness (`tools/harness/`, `node harness.mjs`; in the lab first
  `source ~/tools/chromium-deps/env.sh`), also with `--slow 4 --latency 1500`. A new path on the
  page gets a row in `docs/frontend-test-cases.md` and a case in `tools/harness/cases/`. Colours
  are tokens in `web/index.html` `:root` (Huginn/Muninn family; no amber, orange, yellow or plain
  blue); keep text pairs at WCAG AA (case C4 measures both).
