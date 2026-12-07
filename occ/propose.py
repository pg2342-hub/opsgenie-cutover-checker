"""Claude drafts the review items that code cannot decide. Code checks every draft.

Two kinds of review item go to Claude:

* java_regex: an Opsgenie routing regex that uses Java-only syntax. Claude
  writes a JavaScript regex and test strings. Code then runs the original in a
  real JVM and the rewrite in Node on Claude's strings, on the replay strings
  and on a fixed set of near misses. A rewrite ships only if every run's
  rewrite agrees with Java on every string.
* if_not_closed: an escalation step that keeps paging after an acknowledgement,
  which incident.io has no direct setting for. Claude picks one of the
  documented options and writes a note for the engineer who signs it off. If
  the runs disagree, the item goes to a person.

Requests go through the Message Batches API with one cached system prompt.
Nothing here is applied without the sign-off column in the review sheet.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from .javaregex import java_matches, js_matches
from .port import IF_NOT_CLOSED_OPTIONS, Port

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "proposals"
MODEL = "claude-opus-5-5"

SYSTEM = """You help an engineer move on-call configuration from Opsgenie to incident.io.
You see one review item at a time: something a code translator could not decide on its own.
Your answer is a draft. Code checks it, and an engineer signs off before anything is applied.

Facts you can rely on:
- Opsgenie evaluates a routing condition with operation "matches" using Java's String.matches(pattern),
  which must match the whole string. Java syntax applies: possessive quantifiers (a++), atomic groups,
  \\A, \\z, \\Z, \\Q...\\E quoting, \\p{Alpha} and other POSIX classes, and inline flags such as (?i) and
  (?-i) that switch on or off from that point in the pattern.
- incident.io runs the replacement as JavaScript: new RegExp(pattern, flags).test(value). test() finds a
  match anywhere, so the pattern must anchor itself to the whole string. Do not use the "g" or "y" flags.
  JavaScript has no possessive quantifiers, no atomic groups, no \\A or \\z, no \\Q...\\E and no mid-pattern
  flag switches. Lookaheads, non-capturing groups, named groups and the "u" flag are available.
- Opsgenie escalation rules fire at a delay after the alert is created. A step with condition
  "if-not-acked" stops once someone acknowledges. A step with condition "if-not-closed" keeps going
  after an acknowledgement until the alert is closed. In incident.io an acknowledgement stops the whole
  escalation path, so an "if-not-closed" step has no exact equivalent.

Be exact. When you are unsure, say so in the note rather than guessing."""

REGEX_SCHEMA = {
    "type": "object",
    "properties": {
        "js_pattern": {"type": "string"},
        "flags": {"type": "string"},
        "test_strings": {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "should_match": {"type": "boolean"}},
            "required": ["text", "should_match"], "additionalProperties": False}},
        "reason": {"type": "string"},
    },
    "required": ["js_pattern", "flags", "test_strings", "reason"],
    "additionalProperties": False,
}

NOT_CLOSED_SCHEMA = {
    "type": "object",
    "properties": {
        "option": {"type": "string", "enum": list(IF_NOT_CLOSED_OPTIONS)},
        "reason": {"type": "string"},
        "reviewer_note": {"type": "string"},
    },
    "required": ["option", "reason", "reviewer_note"],
    "additionalProperties": False,
}

# Near misses every rewrite is checked on, on top of Claude's strings and the replay strings.
PROBES = ["", " ", "\n", "\r", "x\r", "db-1\r", "etl-orders\r\n", "x", "X", "a b", "etl-", "ETL-orders", "etl-orders\n", "db-1", "db-", "db-42 x",
          "DB-42 primary", "disk FULL on h", "Disk FULL on h", "DISK FULL on h", "Disk full on h", "disk Full on h",
          "[cron] x", "[CRON] x", "cron x", "[cron]x", "api-checkout 503", "api-checkout 503 x", "api-Check 500",
          "api-chec1 503", "api- 503", "api-é 503"]


def collect(orgs: dict[str, dict]) -> list[dict]:
    """Unique review items across orgs that Claude can draft."""
    from .replay import payloads_for
    items: dict[str, dict] = {}
    for oname, org in orgs.items():
        p = Port(org)
        p.run()
        for it in p.review:
            if it["kind"] == "java_regex":
                pat = it["config"]["pattern"]
                key = "java_regex:" + hashlib.sha1(pat.encode()).hexdigest()[:10]
                x = items.setdefault(key, {"key": key, "kind": "java_regex", "pattern": pat,
                                           "field": it["config"]["field"], "used_in": [], "samples": set()})
                x["used_in"].append(f"{oname}:{it['where']}")
                team = it["where"].split("/")[0]
                rules = [r for r in org["routing_rules"] if r["team"] == team]
                for pl in payloads_for(team, rules):
                    v = pl.get(it["config"]["field"])
                    if isinstance(v, str):
                        x["samples"].add(v)
            elif it["kind"] == "if_not_closed":
                # The choice depends on the shape of the escalation, not on who is in it, so
                # escalations with the same shape share one draft.
                steps = shape(it["config"]["steps"])
                key = "if_not_closed:" + hashlib.sha1(json.dumps(steps, sort_keys=True).encode()).hexdigest()[:10]
                x = items.setdefault(key, {"key": key, "kind": "if_not_closed", "steps": steps, "used_in": []})
                x["used_in"].append(f"{oname}:{it['where']}")
    for x in items.values():
        if "samples" in x:
            x["samples"] = sorted(x["samples"])
    return sorted(items.values(), key=lambda x: x["key"])


def shape(steps: list[dict]) -> list[dict]:
    names: dict[str, str] = {}
    out = []
    for st in steps:
        r = st["recipient"]
        label = names.setdefault(f"{r['type']}:{r['name']}", f"{r['type']} {len(names) + 1}")
        out.append({"condition": st["condition"], "notify_type": st["notify_type"], "delay": st["delay"],
                    "recipient": label})
    return out


def prompt(item: dict) -> str:
    if item["kind"] == "java_regex":
        return ("Rewrite this Opsgenie routing regex for incident.io.\n\n"
                f"Field: {item['field']}\nJava pattern (used with String.matches): {item['pattern']}\n"
                f"Used in {len(item['used_in'])} routing rule(s).\n\n"
                "Return a JavaScript pattern and flags that give the same verdict as Java for every possible "
                "string, 8 to 15 test strings that would catch a wrong rewrite (include near misses and "
                "letter-case cases), whether Java matches each, and a one or two sentence reason.")
    opts = "\n".join(f"- {k}: {v}" for k, v in IF_NOT_CLOSED_OPTIONS.items())
    return ("This Opsgenie escalation has at least one 'if-not-closed' step.\n\n"
            f"Used by {len(item['used_in'])} escalation(s) with this shape.\nSteps (delay in minutes after the alert; "
            "recipients are numbered, the same number means the same recipient):\n"
            f"{json.dumps(item['steps'], indent=1)}\n\nOptions:\n{opts}\n\n"
            "Pick the option that keeps the paging closest to what the team gets today without surprising "
            "anyone, give the reason in one or two sentences, and write a short note for the engineer who "
            "signs this off saying what they should confirm with the team.")


def request(item: dict, run: int, effort: str) -> dict:
    schema = REGEX_SCHEMA if item["kind"] == "java_regex" else NOT_CLOSED_SCHEMA
    return {
        "custom_id": f"{hashlib.sha1(item['key'].encode()).hexdigest()[:16]}-r{run}",
        "params": {
            "model": MODEL,
            "max_tokens": 16000,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": prompt(item)}],
        },
    }


def run_batch(reqs: list[dict]) -> tuple[dict[str, dict], dict]:
    import anthropic
    client = anthropic.Anthropic()
    batch = client.messages.batches.create(requests=reqs)
    print("batch", batch.id, len(reqs), "requests", flush=True)
    while True:
        b = client.messages.batches.retrieve(batch.id)
        if b.processing_status == "ended":
            break
        time.sleep(20)
    out, usage = {}, {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0, "errored": 0}
    for r in client.messages.batches.results(batch.id):
        if r.result.type != "succeeded":
            usage["errored"] += 1
            continue
        m = r.result.message
        u = m.usage
        usage["input"] += u.input_tokens
        usage["cache_read"] += u.cache_read_input_tokens or 0
        usage["cache_write"] += u.cache_creation_input_tokens or 0
        usage["output"] += u.output_tokens
        if m.stop_reason != "end_turn":
            continue
        text = next((c.text for c in m.content if c.type == "text"), "")
        try:
            out[r.custom_id] = json.loads(text)
        except json.JSONDecodeError:
            pass
    # Batch prices: half of $4 / $20 per million tokens; cache reads 0.1x, writes 1.25x of input.
    usage["usd"] = round((usage["input"] * 2 + usage["cache_read"] * 0.2 + usage["cache_write"] * 2.5
                          + usage["output"] * 10) / 1e6, 4)
    return out, usage


def check_regex(item: dict, drafts: list[dict]) -> dict:
    strings = set(item["samples"]) | set(PROBES)
    for d in drafts:
        strings |= {t["text"] for t in d["test_strings"]}
    strings = sorted(strings)
    java = java_matches([(item["pattern"], s) for s in strings])
    truth = dict(zip(strings, java))
    runs = []
    for d in drafts:
        js = js_matches([(d["js_pattern"], d["flags"], s) for s in strings])
        wrong = [s for s, j in zip(strings, js) if j != truth[s]]
        claimed_wrong = [t["text"] for t in d["test_strings"] if str(t["should_match"]).lower() != truth[t["text"]]]
        bad_flags = any(f in d["flags"] for f in "gy")
        runs.append({"js_pattern": d["js_pattern"], "flags": d["flags"], "disagrees_with_java_on": wrong,
                     "test_labels_wrong": claimed_wrong, "ok": not wrong and not bad_flags,
                     "reason": d["reason"]})
    ok = bool(runs) and all(r["ok"] for r in runs)
    return {"key": item["key"], "kind": "java_regex", "pattern": item["pattern"], "used_in": item["used_in"],
            "strings_checked": len(strings), "java_true": sum(v == "true" for v in java), "runs": runs,
            "verified": ok, "ship": ({"pattern": runs[0]["js_pattern"], "flags": runs[0]["flags"]} if ok else None)}


def check_not_closed(item: dict, drafts: list[dict]) -> dict:
    picks = [d["option"] for d in drafts]
    agree = bool(picks) and len(set(picks)) == 1
    return {"key": item["key"], "kind": "if_not_closed", "used_in": item["used_in"], "steps": item["steps"],
            "runs": drafts, "agree": agree, "ship": {"option": picks[0] if agree else "leave_for_person",
                                                    "reason": drafts[0]["reason"] if agree else
                                                    "The drafts disagreed, so a person decides."}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3, help="independent drafts per item (3 for the final pass)")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--dry-run", action="store_true", help="write the requests, call nothing")
    ap.add_argument("--recheck", action="store_true", help="re-run the code checks on saved drafts, call nothing")
    ap.add_argument("--only-failed", action="store_true", help="redo only items that failed the last check")
    a = ap.parse_args()
    from .run_inputs import load_orgs
    orgs = load_orgs()
    items = collect(orgs)
    OUT.mkdir(parents=True, exist_ok=True)
    prev = {}
    if a.only_failed and (OUT / "checked.json").exists():
        prev = {c["key"]: c for c in json.loads((OUT / "checked.json").read_text())}
        items = [i for i in items if not (prev.get(i["key"], {}).get("verified") or prev.get(i["key"], {}).get("agree"))]
    reqs = [request(i, r, a.effort) for i in items for r in range(1, a.runs + 1)]
    (OUT / "requests.json").write_text(json.dumps(reqs, indent=1) + "\n")
    print(len(items), "items,", len(reqs), "requests")
    if a.dry_run:
        return
    if a.recheck:
        drafts = json.loads((OUT / "drafts.json").read_text())
        usage = json.loads((OUT / "usage.json").read_text())
    else:
        drafts, usage = run_batch(reqs)
        (OUT / "drafts.json").write_text(json.dumps(drafts, indent=1, sort_keys=True) + "\n")
    checked = []
    for i in items:
        h = hashlib.sha1(i["key"].encode()).hexdigest()[:16]
        ds = [drafts[f"{h}-r{r}"] for r in range(1, a.runs + 1) if f"{h}-r{r}" in drafts]
        checked.append(check_regex(i, ds) if i["kind"] == "java_regex" else check_not_closed(i, ds))
    redone = {c["key"] for c in checked}
    checked += [c for k, c in prev.items() if k not in redone]
    checked.sort(key=lambda c: c["key"])
    (OUT / "checked.json").write_text(json.dumps(checked, indent=1) + "\n")
    decisions = {"regex": {c["pattern"]: c["ship"] for c in checked if c["kind"] == "java_regex" and c["ship"]}}
    for c in checked:
        if c["kind"] == "if_not_closed":
            for u in c["used_in"]:
                org, esc = u.split(":", 1)
                decisions.setdefault("by_org", {}).setdefault(org, {})[f"if_not_closed:{esc}"] = c["ship"]
    (OUT / "decisions.json").write_text(json.dumps(decisions, indent=1, sort_keys=True) + "\n")
    usage.update({"model": MODEL, "effort": a.effort, "runs_per_item": a.runs, "items": len(items),
                  "requests": len(reqs)})
    (OUT / "usage.json").write_text(json.dumps(usage, indent=1) + "\n")
    print(json.dumps(usage))
    print(sum(c.get("verified", c.get("agree", False)) for c in checked), "of", len(checked), "items passed the checks")


if __name__ == "__main__":
    main()
