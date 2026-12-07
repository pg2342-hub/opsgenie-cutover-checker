"""The orgs the checker runs on: three synthetic orgs and the public configs."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_orgs() -> dict[str, dict]:
    orgs = {}
    for d in ("synthetic", "public"):
        for p in sorted((ROOT / "data" / d).glob("*.json")):
            if p.name == "sources.json":
                continue
            orgs[p.stem] = json.loads(p.read_text())
    return orgs
