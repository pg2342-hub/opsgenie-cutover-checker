"""incident.io semantics, read from the generated Terraform (JSON syntax).

This is the "after" side of the replay. It deliberately does not reuse anything
from occ/port.py: it reads the same resources the provider would apply, so a bug
in the port shows up as a difference instead of being copied into both sides.

The route function (the JavaScript in the alert source attribute) is executed by
Node, exactly as written into the Terraform.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from .timeutil import local, parse_ts

WD = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
REF = re.compile(r"^\$\{(?:data\.)?([a-z_]+)\.([A-Za-z0-9_]+)\.id\}$")


def ref(v: str):
    m = REF.match(v)
    return m.groups() if m else (None, v)


def hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def intervals_active(wis: list[dict], dt: datetime, tz: str) -> bool:
    l = local(dt, tz)
    day, m = l.weekday(), l.hour * 60 + l.minute
    for w in wis:
        d = WD.index(w["weekday"])
        s, e = hm(w["start_time"]), hm(w["end_time"])
        if e > s:
            if day == d and s <= m < e:
                return True
        else:  # runs past midnight into the next day (end 00:00 means up to midnight)
            if day == d and m >= s:
                return True
            if day == (d + 1) % 7 and m < e:
                return True
    return False


class Workspace:
    def __init__(self, tf: dict):
        self.tf = tf
        R = tf.get("resource", {})
        self.users = {n: b["email"] for n, b in tf.get("data", {}).get("incident_user", {}).items()}
        self.schedules = R.get("incident_schedule", {})
        self.rotations: dict[str, list[dict]] = {}
        for n, r in R.get("incident_schedule_rotation", {}).items():
            _, sname = ref(r["schedule_id"])
            self.rotations.setdefault(sname, []).append(r)
        self.paths = R.get("incident_escalation_path", {})
        self.routes = R.get("incident_alert_route", {})
        self.js = R["incident_alert_source_attribute"]["opsgenie_route"]["expression"]["operation"][0]["parse"]["function"]

    # ---- people
    def user(self, v: str) -> str | None:
        if v == "NOBODY":
            return None
        _, n = ref(v)
        return self.users[n]

    # ---- schedules
    def on_call(self, sched: str, dt: datetime) -> set[str]:
        tz = self.schedules[sched]["timezone"]
        out = set()
        for r in self.rotations.get(sched, []):
            if r.get("working_intervals") and not intervals_active(r["working_intervals"], dt, tz):
                continue
            start = parse_ts(r["first_interval_starts_at"])
            if dt < start:
                continue
            h = r["handovers"][0]
            unit = {"hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(weeks=1)}[h["interval_type"]]
            k = int((dt - start) // (unit * h["interval"]))
            users = r["users"]
            c = int(r.get("concurrent_shifts", 1))
            for j in range(c):
                u = self.user(users[(k * c + j) % len(users)])
                if u:
                    out.add(u)
        return out

    # ---- escalation paths
    def run_path(self, pname: str, t0: datetime, start_min: int, out: list, ack: dict, horizon: int) -> int:
        p = self.paths[pname]
        seqs = p["sequences"]
        wh = {w["id"]: w for w in p.get("working_hours", [])}
        cursor = start_min
        loops: Counter = Counter()

        def run_seq(name: str) -> bool:
            nonlocal cursor
            nodes = seqs[name]["nodes"]
            i = 0
            while i < len(nodes):
                if cursor > horizon:
                    return False
                if ack["at"] is not None and cursor >= ack["at"]:
                    return False
                n = nodes[i]
                if "level" in n:
                    who = set()
                    for tg in n["level"]["targets"]:
                        kind, rid = ref(tg["id"])
                        if tg["type"] == "user":
                            who.add(self.users[rid])
                        elif tg["type"] == "schedule":
                            who |= self.on_call(rid, t0 + timedelta(minutes=cursor))
                    if who:
                        out.append((cursor, frozenset(who)))
                        if ack["after"] is not None and ack["at"] is None:
                            ack["at"] = cursor + ack["after"]
                    cursor += n["level"]["time_to_ack_seconds"] // 60
                elif "delay" in n:
                    cursor += n["delay"]["delay_seconds"] // 60
                elif "branch" in n:
                    w = wh[n["branch"]["if"]["working_hours_active"]]
                    active = intervals_active(w["weekday_intervals"], t0 + timedelta(minutes=cursor), w["timezone"])
                    nxt = n["branch"]["then"] if active else n["branch"].get("else")
                    return run_seq(nxt) if nxt else False
                elif "loop" in n:
                    back = n["loop"]["back_to"]
                    if loops[back] < n["loop"]["times"]:
                        loops[back] += 1
                        i = next(j for j, x in enumerate(nodes) if x.get("id") == back)
                        continue
                elif "escalation_path" in n:
                    _, other = ref(n["escalation_path"]["escalation_path_id"])
                    cursor = self.run_path(other, t0, cursor, out, ack, horizon)
                    return False
                i += 1
            return True

        run_seq(p["start"])
        return cursor

    def timeline(self, alert: dict, key: str, horizon: int = 60, ack_after: int | None = None):
        out: list = []
        for name, r in self.routes.items():
            if not r.get("enabled", True):
                continue
            hit = True
            for g in r["condition_groups"]:
                for c in g["conditions"]:
                    lit = c["param_bindings"][0]["array_value"][0]["literal"]
                    if c["operation"] == "one_of":
                        hit = hit and key == lit
                    elif c["operation"] == "contains":
                        hit = hit and lit in key
                    else:
                        raise ValueError(c["operation"])
            if not hit:
                continue
            for tg in r["escalation_config"]["escalation_targets"]:
                for v in tg["escalation_paths"]["array_value"]:
                    _, pname = ref(v["literal"])
                    ack = {"after": ack_after, "at": None}
                    self.run_path(pname, alert["_t"], 0, out, ack, horizon)
        return sorted(out, key=lambda x: (x[0], sorted(x[1])))


def route_keys(js: str, payloads: list[dict]) -> list[str]:
    """Run the route function from the Terraform in Node, once per payload."""
    with tempfile.TemporaryDirectory() as d:
        dp = Path(d)
        (dp / "route.js").write_text("module.exports = function ($) { return " + js + "; };\n")
        (dp / "in.json").write_text(json.dumps(payloads))
        runner = (
            "const f = require('./route.js');\n"
            "const xs = require('./in.json');\n"
            "const out = xs.map(x => { try { return String(f(x)); } catch (e) { return 'ERROR: ' + e.message; } });\n"
            "process.stdout.write(JSON.stringify(out));\n")
        (dp / "run.js").write_text(runner)
        res = subprocess.run(["node", "run.js"], cwd=d, capture_output=True, text=True, check=True)
        return json.loads(res.stdout)
