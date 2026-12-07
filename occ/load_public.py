"""Normalise public Opsgenie Terraform configs from GitHub into the checker's JSON shape.

Sources are pinned in data/public/sources.json and fetched by scripts/fetch_public.sh.
Public configs come in whatever shape their authors chose (plain resources, dynamic
blocks over a YAML file, a YAML-driven module), which is also how customer configs
arrive. Each loader resolves references to names so the engines never see raw IDs.

Where a config leaves something to Opsgenie's defaults (no routing rule written),
the loader adds the default Opsgenie would use and marks it "implied": true.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import hcl2
import yaml

REF = re.compile(r"^\$\{(data\.)?(opsgenie_[a-z_]+)\.([A-Za-z0-9_]+)\.(id|username|name)\}$")


def unq(v):
    if isinstance(v, str) and len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        return v[1:-1]
    return v


def clean(o):
    """Strip python-hcl2's quoting and block markers."""
    if isinstance(o, dict):
        return {unq(k): clean(v) for k, v in o.items() if k != "__is_block__"}
    if isinstance(o, list):
        return [clean(x) for x in o]
    return unq(o)


def load_tf(paths: list[Path]) -> dict:
    res: dict[str, dict] = {}
    data: dict[str, dict] = {}
    for p in paths:
        d = hcl2.load(p.open())
        for block in d.get("resource", []):
            for rtype, named in clean(block).items():
                for name, body in named.items():
                    res.setdefault(rtype, {})[name] = body
        for block in d.get("data", []):
            for rtype, named in clean(block).items():
                for name, body in named.items():
                    data.setdefault(rtype, {})[name] = body
    return {"resource": res, "data": data}


class Resolver:
    def __init__(self, tf: dict, data_users: dict[str, str] | None = None):
        self.tf = tf
        self.data_users = data_users or {}

    def ref(self, v: str) -> str:
        m = REF.match(v.strip()) if isinstance(v, str) else None
        if not m:
            return v
        is_data, rtype, name, _ = m.groups()
        if is_data:
            return self.data_users[name]
        body = self.tf["resource"][rtype][name]
        if rtype == "opsgenie_user":
            return body["username"]
        return body["name"]


def _list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def from_tf(tf: dict, r: Resolver, dynamic_members: list[str] | None = None, default_tz="UTC") -> dict:
    R = tf["resource"]

    def tzv(v):
        # A timezone set from a local or variable (t-young31 reads it from config.yaml)
        return default_tz if (not v or str(v).startswith("${")) else v

    users = [{"username": u["username"], "full_name": u.get("full_name", ""), "timezone": tzv(u.get("timezone"))}
             for u in R.get("opsgenie_user", {}).values()]
    for uname in r.data_users.values():
        users.append({"username": uname, "full_name": "(existing account owner)", "timezone": default_tz})
    teams = []
    for name, t in R.get("opsgenie_team", {}).items():
        members = [{"username": r.ref(m["id"]), "role": m.get("role", "user")} for m in _list(t.get("member"))]
        if not members and dynamic_members:
            members = [{"username": u, "role": "user"} for u in dynamic_members]
        teams.append({"name": t["name"], "members": members,
                      "delete_default_resources": str(t.get("delete_default_resources", "false")).lower() == "true"})
    team_of_sched = {}
    schedules = {}
    for name, s in R.get("opsgenie_schedule", {}).items():
        owner = r.ref(s["owner_team_id"]) if s.get("owner_team_id") else None
        schedules[s["name"]] = {"name": s["name"], "timezone": tzv(s.get("timezone")), "team": owner, "rotations": []}
        team_of_sched[s["name"]] = owner
    for name, rot in R.get("opsgenie_schedule_rotation", {}).items():
        sched = r.ref(rot["schedule_id"])
        parts = [{"type": p["type"], **({"name": r.ref(p["id"])} if p.get("id") else {})}
                 for p in _list(rot.get("participant"))]
        if not parts and dynamic_members:
            parts = [{"type": "user", "name": u} for u in dynamic_members]
        out = {"name": rot.get("name", name), "type": rot["type"], "length": int(rot.get("length", 1)),
               "start_date": rot["start_date"], "participants": parts}
        if rot.get("end_date"):
            out["end_date"] = rot["end_date"]
        trs = _list(rot.get("time_restriction"))
        if trs:
            tr = trs[0]
            key = "restriction" if tr["type"] == "time-of-day" else "restrictions"
            out["time_restriction"] = {"type": tr["type"], "restrictions": _list(tr.get(key) or tr.get("restriction"))}
        schedules[sched]["rotations"].append(out)
    escalations = []
    for name, e in R.get("opsgenie_escalation", {}).items():
        rules = []
        for x in _list(e.get("rules")):
            rec = _list(x["recipient"])[0]
            rules.append({"condition": x["condition"], "notify_type": x["notify_type"], "delay": int(x["delay"]),
                          "recipient": {"type": rec["type"], "name": r.ref(rec["id"])}})
        out = {"name": e["name"], "team": r.ref(e["owner_team_id"]) if e.get("owner_team_id") else None, "rules": rules}
        rep = _list(e.get("repeat"))
        if rep:
            out["repeat"] = {k: rep[0][k] for k in rep[0]}
        escalations.append(out)
    rules = []
    for name, x in R.get("opsgenie_team_routing_rule", {}).items():
        crit = _list(x.get("criteria"))[0]
        notify = _list(x.get("notify"))[0]
        n = {"type": notify["type"]}
        if notify.get("id"):
            n["name"] = r.ref(notify["id"])
        rules.append({"team": r.ref(x["team_id"]), "name": x.get("name", name), "order": int(x.get("order", 0)),
                      "timezone": tzv(x.get("timezone")),
                      "criteria": {"type": crit["type"], "conditions": [
                          {"field": c["field"], "operation": c["operation"], "expected_value": c.get("expected_value", ""),
                           "not": str(c.get("not", "false")).lower() == "true", **({"key": c["key"]} if c.get("key") else {})}
                          for c in _list(crit.get("conditions"))]},
                      "notify": n})
    return finish({"users": users, "teams": teams, "schedules": list(schedules.values()),
                   "escalations": escalations, "routing_rules": rules, "timezone": default_tz})


def from_cloudposse(root: Path) -> dict:
    y = {}
    for f in (root / "examples/config/resources").glob("*.yaml"):
        y.update(yaml.safe_load(f.read_text()) or {})
    users = [{"username": u["username"], "full_name": u["full_name"], "timezone": u["timezone"]} for u in y["users"]]
    teams = []
    for t in y["teams"]:
        mem = t.get("members") or []
        mem = mem if isinstance(mem, list) else [mem]
        teams.append({"name": t["name"], "members": [{"username": m["username"], "role": m.get("role", "user")} for m in mem],
                      "delete_default_resources": bool(t.get("delete_default_resources"))})
    schedules = {s["name"]: {"name": s["name"], "timezone": s["timezone"], "team": s["owner_team_name"], "rotations": []}
                 for s in y["schedules"]}
    for rot in y["schedule_rotations"]:
        parts = [{"type": p["type"], **({"name": p["username"]} if p.get("username") else {})} for p in rot["participants"]]
        out = {"name": rot["name"], "type": rot["type"], "length": rot["length"], "start_date": rot["start_date"],
               "participants": parts}
        if rot.get("time_restriction"):
            out["time_restriction"] = {"type": rot["time_restriction"]["type"],
                                       "restrictions": rot["time_restriction"]["restrictions"]}
        schedules[rot["schedule_name"]]["rotations"].append(out)
    escalations = [{"name": e["name"], "team": e["owner_team_name"], "rules": [
        {"condition": x["condition"], "notify_type": x["notify_type"], "delay": x["delay"],
         "recipient": {"type": x["recipient"]["type"],
                       "name": x["recipient"].get("team_name") or x["recipient"].get("username") or x["recipient"].get("schedule_name")}}
        for x in e["rules"]]} for e in y["escalations"]]
    rules = [{"team": x["owner_team_name"], "name": x["name"], "order": x["order"], "timezone": "UTC",
              "criteria": {"type": x["criteria"]["type"], "conditions": [
                  {"field": c["field"], "operation": c["operation"], "expected_value": c.get("expected_value", ""),
                   "not": bool(c.get("not"))} for c in x["criteria"].get("conditions", [])]},
              "notify": {"type": x["notify"][0]["type"], "name": x["notify"][0]["name"]}} for x in y["team_routing_rules"]]
    return finish({"users": users, "teams": teams, "schedules": list(schedules.values()), "escalations": escalations,
                   "routing_rules": rules, "timezone": "America/Los_Angeles"})


def finish(org: dict) -> dict:
    """Add the defaults Opsgenie applies where the config is silent, marked implied."""
    have = {r["team"] for r in org["routing_rules"]}
    for t in org["teams"]:
        if t["name"] in have:
            continue
        sched = next((s for s in org["schedules"] if s["team"] == t["name"] and s["rotations"]), None)
        if sched is None:
            continue
        # Opsgenie's default routing sends a team's alerts to its on-call schedule.
        org["routing_rules"].append({"team": t["name"], "name": "default (implied)", "order": 99, "timezone": sched["timezone"],
                                     "criteria": {"type": "match-all"}, "notify": {"type": "schedule", "name": sched["name"]},
                                     "implied": True})
    # Teams that own rules but have no on-call anywhere still get replayed: they show who Opsgenie would page.
    return org


SOURCES = {
    "cloudposse-example": lambda root: from_cloudposse(root),
    "service-alerting-prototype": lambda root: from_tf(
        load_tf([root / "main.tf"]), Resolver(load_tf([root / "main.tf"]), {"admin": "admin@example.com"}),
        dynamic_members=["test1@example.com", "admin@example.com"], default_tz="Europe/London"),
    "dominigeiger-infra": lambda root: from_tf(load_tf([root / "opsgenie.tf"]), Resolver(load_tf([root / "opsgenie.tf"])),
                                               default_tz="Europe/Oslo"),
    "pgr301-exam-infrastructure": lambda root: from_tf(load_tf([root / "alert.tf"]), Resolver(load_tf([root / "alert.tf"])),
                                                       default_tz="Europe/Oslo"),
    "exam-pgr301-infrastructure": lambda root: from_tf(
        load_tf([root / "opsgenie.tf"]), Resolver(load_tf([root / "opsgenie.tf"]), {"opsgenie_owner": "owner@example.com"}),
        default_tz="Europe/Oslo"),
}


def main(base: Path):
    srcs = json.loads((base / "data/public/sources.json").read_text())
    for s in srcs:
        root = base / "vendor" / s["name"]
        org = SOURCES[s["name"]](root)
        org.update({"name": s["name"], "source": "public", "repo": s["repo"], "commit": s["commit"], "paths": s["paths"]})
        (base / "data/public" / f"{s['name']}.json").write_text(json.dumps(org, indent=1) + "\n")
        print(s["name"], len(org["users"]), "users", len(org["schedules"]), "schedules",
              sum(len(x["rotations"]) for x in org["schedules"]), "rotations", len(org["escalations"]), "escalations",
              len(org["routing_rules"]), "routing rules")


if __name__ == "__main__":
    main(Path(__file__).resolve().parents[1])
