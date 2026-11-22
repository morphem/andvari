"""Write a copy of the X1 Claude logs that keeps only assistant usage lines absent from the lab logs."""
import json, os, sys, pathlib
lab = pathlib.Path(os.path.expanduser("~/.claude/projects"))
x1 = pathlib.Path(sys.argv[1]); out = pathlib.Path(sys.argv[2])
def key(o):
    m = o.get("message") or {}
    return (m.get("id"), o.get("requestId")) if isinstance(m, dict) and m.get("usage") else None
seen = set()
for f in lab.rglob("*.jsonl"):
    for line in open(f, errors="replace"):
        try: k = key(json.loads(line))
        except Exception: continue
        if k: seen.add(k)
kept = dropped = 0
for f in x1.rglob("*.jsonl"):
    rows = []
    for line in open(f, errors="replace"):
        try: o = json.loads(line)
        except Exception: continue
        k = key(o)
        if not k: continue
        if k in seen: dropped += 1
        else: kept += 1; rows.append(line if line.endswith("\n") else line + "\n")
    if rows:
        t = out / "projects" / f.relative_to(x1); t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text("".join(rows))
print(f"lab keys {len(seen)}  x1 kept {kept}  dropped (already in lab) {dropped}")
