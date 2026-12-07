#!/usr/bin/env bash
# Fetch the public Opsgenie configs at pinned commits into vendor/ (not committed).
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p vendor
python3 - <<'PY'
import json, subprocess, pathlib
for s in json.load(open("data/public/sources.json")):
    d = pathlib.Path("vendor") / s["name"]
    if (d / ".git").exists():
        continue
    d.mkdir(parents=True, exist_ok=True)
    run = lambda *a: subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True)
    run("init", "-q")
    run("remote", "add", "origin", f"https://github.com/{s['repo']}")
    run("fetch", "-q", "--depth", "1", "origin", s["commit"])
    run("checkout", "-q", "FETCH_HEAD")
    print("fetched", s["repo"], s["commit"][:10])
PY
