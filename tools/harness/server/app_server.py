"""The harness server: the REAL Andvari app (andvari.server:app) on a synthetic ledger.

    python tools/harness/server/app_server.py --port 8811 --workdir out/srv-0

What is real: every route, the SQLite schema and migrations, the queries, the
insight rules, the page as served. What is not: the data (fixture.py builds it
in --workdir, never the owner's database) and the hourly ccusage loop (off:
ANDVARI_LOOP=0, no spaces).

Two harness-only routes, under /__harness/ (the app itself gets none):
- GET  /__harness/health    -> version and what each dataset holds;
- POST /__harness/dataset   -> {"name": "synthetic" | "empty"}: the database
  the next request reads. A case sets it before its first page load.
"""

import argparse
import os
import re
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--workdir", required=True)
    a = ap.parse_args()
    work = Path(a.workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)

    # Before the app is imported: no loop, no log folders, a key file the page never uses.
    os.environ["ANDVARI_LOOP"] = "0"
    os.environ["ANDVARI_SPACES"] = ""
    os.environ["ANDVARI_WEB_DIR"] = str(REPO / "web")
    (work / "ingest_key").write_text("harness-key\n")
    os.environ["ANDVARI_INGEST_KEY_FILE"] = str(work / "ingest_key")

    import uvicorn
    from fastapi import Body

    sys.path.insert(0, str(Path(__file__).parent))
    import fixture
    from andvari import server

    today = server.today()
    datasets = {}
    for name in ("synthetic", "empty"):
        path = work / f"{name}.sqlite"
        path.unlink(missing_ok=True)
        datasets[name] = {"path": str(path), **fixture.build(str(path), today, empty=name == "empty")}
    os.environ["ANDVARI_DB"] = datasets["synthetic"]["path"]
    version = re.search(r'^version = "(.+)"', (REPO / "pyproject.toml").read_text(), re.M)[1]

    @server.app.get("/__harness/health", include_in_schema=False)
    def health():
        current = next(n for n, d in datasets.items() if d["path"] == os.environ["ANDVARI_DB"])
        return {"ok": True, "version": version, "dataset": current, "datasets": datasets}

    @server.app.post("/__harness/dataset", include_in_schema=False)
    def dataset(name: str = Body(embed=True)):
        os.environ["ANDVARI_DB"] = datasets[name]["path"]
        return {"dataset": name}

    # The runner holds our stdin open; when it dies, stdin closes and so do we.
    def watch_parent():
        sys.stdin.read()
        os._exit(0)
    threading.Thread(target=watch_parent, daemon=True).start()

    uvicorn.run(server.app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
