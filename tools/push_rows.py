"""Push ccusage daily JSON files to the Andvari ingest API.

Usage: push_rows.py MACHINE SOURCE=FILE [SOURCE=FILE ...] < ingest_key
"""
import json, sys, urllib.request
from dataclasses import asdict
from andvari.ingest import parse

URL = "http://192.168.1.10:4195/api/ingest"  # LAN only; SWAG answers 404 for this path

machine, pairs = sys.argv[1], sys.argv[2:]
rows = []
for pair in pairs:
    source, path = pair.split("=", 1)
    rows += parse(source, json.load(open(path)))
body = {"machine": machine, "person": "krzysztof", "rows": [asdict(r) for r in rows]}
req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={
    "Authorization": f"Bearer {sys.stdin.read().strip()}", "Content-Type": "application/json"})
print(len(rows), "rows ->", urllib.request.urlopen(req).read().decode())
