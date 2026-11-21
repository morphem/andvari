# andvari

This project is anything else. It is in the owner's lab space. Add the project's own context here (goal, stack, how to run).

- Code, comments, docs and commits in English; talk to the owner in Polish.
- Commit to git after each working step, with a clear message.
- Test static pages at https://lab.example.com/dev/andvari/ (serves `publish/`, only to the
  logged-in owner).

## Project context

Andvari is the LLM usage ledger for the lab: daily tokens and cost per source, provider and
model. Start with `README.md` (how to run, decisions) and `docs/design.md` (design, next steps).

- Stack: Python with uv, SQLite, stdlib only at run time. Tests: `uv run pytest`.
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
