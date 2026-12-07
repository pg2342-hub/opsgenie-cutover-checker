"""Port every org three ways and replay a week of alerts through each.

naive    : a one-to-one port, the way a quick script would do it
checked  : the checker's port, with review items left open
reviewed : the checked port plus the drafts in results/proposals/decisions.json
           that passed the code checks (an engineer still signs each one off)

No API calls. Writes generated/<org>/<variant>/main.tf.json, results/<org>.json,
results/review/<org>.csv and results/summary.json.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from occ.port import Port  # noqa: E402
from occ.replay import replay  # noqa: E402
from occ.run_inputs import load_orgs  # noqa: E402


def org_decisions(all_dec: dict, org: str) -> dict:
    d = {"regex": all_dec.get("regex", {})}
    d.update(all_dec.get("by_org", {}).get(org, {}))
    return d


def main():
    dec_path = ROOT / "results" / "proposals" / "decisions.json"
    all_dec = json.loads(dec_path.read_text()) if dec_path.exists() else {}
    checked_path = ROOT / "results" / "proposals" / "checked.json"
    drafts = {}
    if checked_path.exists():
        for c in json.loads(checked_path.read_text()):
            drafts[c["key"]] = c
            for u in c.get("used_in", []) if c["kind"] == "if_not_closed" else []:
                drafts[f"if_not_closed:{u}"] = c
    summary = {}
    (ROOT / "results" / "review").mkdir(parents=True, exist_ok=True)
    for name, org in load_orgs().items():
        variants = [("naive", True, None), ("checked", False, None)]
        if all_dec:
            variants.append(("reviewed", False, org_decisions(all_dec, name)))
        out = {"org": name, "synthetic": name.startswith("synthetic"), "people": len(org["users"]),
               "teams": len(org["teams"]), "schedules": len(org["schedules"]),
               "routing_rules": len(org["routing_rules"]), "variants": {}}
        review = []
        for label, naive, decisions in variants:
            p = Port(org, naive=naive, decisions=decisions)
            tf = p.run()
            g = ROOT / "generated" / name / label
            g.mkdir(parents=True, exist_ok=True)
            (g / "main.tf.json").write_text(json.dumps(tf, indent=1) + "\n")
            r = replay(org, tf, label)
            r["review_items"] = len(p.review)
            r["notes"] = p.notes
            out["variants"][label] = r
            if label == "checked":
                review = p.review
        rows = []
        for it in review:
            if it["kind"] == "java_regex":
                import hashlib
                c = drafts.get("java_regex:" + hashlib.sha1(it["config"]["pattern"].encode()).hexdigest()[:10])
                draft = json.dumps(c["ship"]) if c and c["ship"] else ""
                status = ("passed code check" if c and c["verified"] else "failed code check" if c else "no draft")
            elif it["kind"] == "if_not_closed":
                c = drafts.get(f"if_not_closed:{name}:{it['where']}")
                draft = c["ship"]["option"] if c else ""
                status = ("drafts agree" if c and c["agree"] else "drafts disagree" if c else "no draft")
            else:
                draft, status = "", "for a person"
            rows.append({"id": it["id"], "kind": it["kind"], "where": it["where"], "what": it["detail"],
                         "draft": draft, "check": status, "signed_off_by": ""})
        with open(ROOT / "results" / "review" / f"{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["id", "kind", "where", "what", "draft", "check", "signed_off_by"])
            w.writeheader()
            w.writerows(rows)
        out["review"] = rows
        (ROOT / "results" / f"{name}.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
        summary[name] = {k: out[k] for k in ("synthetic", "people", "teams", "schedules", "routing_rules")}
        for label, r in out["variants"].items():
            summary[name][label] = {"scenarios": r["scenarios"], "different": r["different"],
                                    "by_cause": r["by_cause"], "review_items": r["review_items"],
                                    "route_errors": r["route_errors"]}
        print(name, {k: (v["different"], v["scenarios"]) for k, v in out["variants"].items()}, flush=True)
    (ROOT / "results" / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")


if __name__ == "__main__":
    main()
