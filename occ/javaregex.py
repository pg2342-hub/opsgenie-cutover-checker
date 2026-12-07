"""Check regex verdicts with Java itself (Opsgenie's engine) and with Node (incident.io's)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JAVA_ONLY = ("\\Q", "++", "*+", "?+", "}+", "\\A", "\\z", "\\Z", "\\G", "\\p{", "\\P{")


def needs_model(pattern: str) -> bool:
    """True when a pattern uses Java syntax that the code-side translation does not cover."""
    body = pattern[4:] if pattern.startswith("(?i)") else pattern
    return any(tok in body for tok in JAVA_ONLY) or "(?" in body.replace("(?:", "")


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def java_matches(pairs: list[tuple[str, str]]) -> list[str]:
    if not pairs:
        return []
    inp = "\n".join(f"{_esc(p)}\t{_esc(v)}" for p, v in pairs) + "\n"
    res = subprocess.run(["java", str(ROOT / "tools" / "RegexCheck.java")], input=inp, capture_output=True,
                         text=True, check=True)
    return res.stdout.split()


def js_matches(items: list[tuple[str, str, str]]) -> list[str]:
    """items: (pattern, flags, value) -> 'true' / 'false' / 'error' with RegExp(pattern, flags).test(value)."""
    if not items:
        return []
    code = ("const xs = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
            "process.stdout.write(xs.map(([p, f, v]) => { try { return String(new RegExp(p, f).test(v)); }"
            " catch (e) { return 'error'; } }).join('\\n'));")
    res = subprocess.run(["node", "-e", code], input=json.dumps(items), capture_output=True, text=True, check=True)
    return res.stdout.split()
