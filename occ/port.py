"""Write incident.io Terraform (JSON syntax) for a normalised Opsgenie org.

Two ports come out of the same config:

* "checked": what this tool ships. Code ports everything with an exact
  incident.io equivalent. The few things without one become review items that
  the model proposes a handling for (occ/propose.py), and a person signs off.
* "naive": the port a careful person might write by hand in an afternoon,
  rule for rule. It is here so the replay can show what goes wrong without
  the checker. Each shortcut is listed in NAIVE_SHORTCUTS.

Terraform JSON syntax is plain Terraform; `terraform fmt` is not needed and the
engines in occ/incidentio.py read the same file the provider would.
"""

from __future__ import annotations

import json
import re

from .javaregex import needs_model
from .opsgenie import DAY_INDEX

WD = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

NAIVE_SHORTCUTS = {
    "one_route_per_rule": "one alert route per Opsgenie rule; incident.io runs every route that matches, Opsgenie stops at the first",
    "route_hours_dropped": "routing-rule time restrictions left out, because alert routes have no time condition",
    "next_as_current": "'next on-call' paged as the current on-call",
    "team_slot_dropped": "a team in a rotation left out, because rotations take people",
    "end_2359": "a window ending at midnight written as 23:59, because 24:00 is rejected",
    "regex_as_is": "Opsgenie (Java) regexes pasted into JavaScript unchanged",
    "not_closed_as_not_acked": "'if not closed' steps treated like every other step",
    "end_date_dropped": "a rotation's end date left out, because incident.io rotations have none",
}


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
    return ("r_" + s) if (not s or s[0].isdigit()) else s


def hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


# ---------------------------------------------------------------- windows

def week_windows(tr: dict) -> list[tuple[int, int]]:
    """Opsgenie restriction as [start, end) minute-of-week windows (end may exceed a week)."""
    out = []
    if tr["type"] == "time-of-day":
        for r in tr["restrictions"]:
            s = r["start_hour"] * 60 + r["start_min"]
            e = r["end_hour"] * 60 + r["end_min"]
            if e <= s:
                e += 1440
            for d in range(7):
                out.append((d * 1440 + s, d * 1440 + e))
    else:
        for r in tr["restrictions"]:
            s = DAY_INDEX[r["start_day"]] * 1440 + r["start_hour"] * 60 + r["start_min"]
            e = DAY_INDEX[r["end_day"]] * 1440 + r["end_hour"] * 60 + r["end_min"]
            if e <= s:
                e += 7 * 1440
            out.append((s, e))
    return out


def to_working_intervals(tr: dict, naive: bool = False) -> list[dict]:
    """incident.io working_intervals for an Opsgenie restriction.

    incident.io takes one window per weekday with start and end as HH:MM, no 24:00,
    and accepts an end before the start as "runs past midnight into the next day".
    A window is cut into day pieces; a piece that reaches midnight is written to end at
    00:00, which only works when it starts after 00:00, so a whole day becomes two
    halves (00:00 to 12:00, then 12:00 to 00:00).
    """
    pieces: list[tuple[int, int, int]] = []  # (weekday, start_min, end_min) end may be 1440
    crossing: list[dict] = []
    for s, e in week_windows(tr):
        # A window shorter than a day that crosses one midnight maps one to one.
        if e - s < 1440 and (s // 1440) != ((e - 1) // 1440) and e % 1440 != 0:
            crossing.append({"weekday": WD[(s // 1440) % 7], "start_time": hm(s % 1440), "end_time": hm(e % 1440)})
            continue
        t = s
        while t < e:
            day = (t // 1440) % 7
            day_start = (t // 1440) * 1440
            end = min(e, day_start + 1440)
            pieces.append((day, t - day_start, end - day_start))
            t = end
    # merge pieces that touch on the same day
    pieces.sort()
    merged: list[list[int]] = []
    for d, s, e in pieces:
        if merged and merged[-1][0] == d and merged[-1][2] >= s:
            merged[-1][2] = max(merged[-1][2], e)
        else:
            merged.append([d, s, e])
    out = list(crossing)
    for d, s, e in merged:
        if e < 1440:
            out.append({"weekday": WD[d], "start_time": hm(s), "end_time": hm(e)})
        elif naive:
            out.append({"weekday": WD[d], "start_time": hm(s), "end_time": "23:59"})
        elif s > 0:
            out.append({"weekday": WD[d], "start_time": hm(s), "end_time": "00:00"})
        else:
            out.append({"weekday": WD[d], "start_time": "00:00", "end_time": "12:00"})
            out.append({"weekday": WD[d], "start_time": "12:00", "end_time": "00:00"})
    return sorted(out, key=lambda w: (WD.index(w["weekday"]), w["start_time"]))


# ---------------------------------------------------------------- route function (JavaScript)

def js_regex(p: str, naive: bool) -> str:
    """A JavaScript regex literal with Java's String.matches semantics (whole string)."""
    if naive:
        return "new RegExp(" + json.dumps(p) + ")"
    if needs_model(p):
        return "/(?!)/"  # no safe code translation: matches nothing until a reviewed rewrite exists
    flags = ""
    if p.startswith("(?i)"):
        p, flags = p[4:], "i"
    return "new RegExp(" + json.dumps("^(?:" + p + ")$") + ", " + json.dumps(flags) + ")"


def js_condition(c: dict, naive: bool, regex_override: dict | None = None) -> str:
    f, op, v = c["field"], c["operation"], c.get("expected_value", "")
    V = json.dumps(v)
    if f == "tags":
        vals = "(a.tags||[])"
    elif f == "extra-properties":
        vals = f"(Object.prototype.hasOwnProperty.call(a.details||{{}}, {json.dumps(c.get('key'))}) ? [a.details[{json.dumps(c.get('key'))}]] : [])"
    elif f == "priority":
        vals = "[a.priority||'P3']"
    else:
        vals = f"(a[{json.dumps(f)}]==null ? [] : [a[{json.dumps(f)}]])"
    if f == "extra-properties" and op == "contains-key":
        e = f"Object.prototype.hasOwnProperty.call(a.details||{{}}, {V})"
    elif f == "extra-properties" and op == "contains-value":
        e = f"Object.values(a.details||{{}}).includes({V})"
    elif op == "is-empty":
        e = f"{vals}.every(x => x === '')"
    elif op == "equals":
        e = f"{vals}.some(x => x === {V})"
    elif op == "equals-ignore-whitespace":
        e = f"{vals}.some(x => x.replace(/\\s+/g,'') === {json.dumps(re.sub(r'\s+', '', v))})"
    elif op == "contains":
        e = f"{vals}.some(x => x === {V})" if f == "tags" else f"{vals}.some(x => x.includes({V}))"
    elif op == "starts-with":
        e = f"{vals}.some(x => x.startsWith({V}))"
    elif op == "ends-with":
        e = f"{vals}.some(x => x.endsWith({V}))"
    elif op == "matches":
        if regex_override and v in regex_override:
            rx = regex_override[v]
            lit = "new RegExp(" + json.dumps(rx["pattern"]) + ", " + json.dumps(rx.get("flags", "")) + ")"
        else:
            lit = js_regex(v, naive)
        e = f"{vals}.some(x => {lit}.test(x))"
    elif op in ("greater-than", "less-than") and f == "priority":
        p = int(v[1])
        cmp = "<" if op == "greater-than" else ">"
        e = f"{vals}.some(x => parseInt(x.slice(1)) {cmp} {p})"
    else:
        raise ValueError(op)
    return f"(!({e}))" if c.get("not") else f"({e})"


def js_criteria(cr: dict, naive: bool, regex_override=None) -> str:
    if cr["type"] == "match-all":
        return "true"
    parts = [js_condition(c, naive, regex_override) for c in cr.get("conditions", [])]
    if not parts:
        return "true"
    j = " && " if cr["type"] == "match-all-conditions" else " || "
    return "(" + j.join(parts) + ")"


def rule_key(rule: dict) -> str:
    return slug(rule["team"]) + "__" + slug(rule["name"]) + f"_{rule['order']}"


# ---------------------------------------------------------------- the port

class Port:
    def __init__(self, org: dict, naive: bool = False, decisions: dict | None = None):
        self.org = org
        self.naive = naive
        self.decisions = decisions or {}
        self.tf: dict = {"terraform": {"required_providers": {"incident": {"source": "incident-io/incident", "version": "~> 7.0"}}},
                         "data": {"incident_user": {}}, "resource": {}}
        self.review: list[dict] = []
        self.notes: list[str] = []
        self.teams = {t["name"]: t for t in org["teams"]}
        self.scheds = {s["name"]: s for s in org["schedules"]}

    # ---- helpers
    def res(self, rtype: str, name: str, body: dict) -> str:
        self.tf["resource"].setdefault(rtype, {})[name] = body
        return f"${{{rtype}.{name}.id}}"

    def uid(self, email: str) -> str:
        n = slug(email.split("@")[0])
        self.tf["data"]["incident_user"][n] = {"email": email}
        return f"${{data.incident_user.{n}.id}}"

    def members(self, team: str, role: str | None = None) -> list[str]:
        t = self.teams.get(team)
        return [m["username"] for m in (t["members"] if t else []) if role is None or m.get("role") == role]

    def item(self, kind: str, where: str, detail: str, config: dict, **kw):
        it = {"id": f"{kind}:{where}", "kind": kind, "where": where, "detail": detail, "config": config, **kw}
        self.review.append(it)
        return it

    # ---- schedules
    def schedule(self, s: dict, shift: int = 0, suffix: str = "") -> str | None:
        name = s["name"] + suffix
        sid = self.res("incident_schedule", slug(name), {"name": name, "timezone": s["timezone"]})
        n_rot = 0
        for rot in s["rotations"]:
            parts = rot["participants"]
            team_parts = [p for p in parts if p["type"] == "team"]
            base = {"schedule_id": sid, "first_interval_starts_at": rot["start_date"],
                    "handovers": [{"interval": int(rot.get("length", 1)), "interval_type": rot["type"]}],
                    "scheduling_mode": "sequential"}
            if rot.get("time_restriction") and not shift:
                base["working_intervals"] = to_working_intervals(rot["time_restriction"], self.naive)
            if rot.get("end_date") and not self.naive:
                self.notes.append(f"rotation '{rot['name']}' on '{s['name']}' ended {rot['end_date']}; Opsgenie pages nobody from it, so it is not ported")
                continue
            if team_parts and len(parts) == 1:
                if self.naive:
                    continue  # team_slot_dropped
                ms = self.members(team_parts[0]["name"])
                if not ms:
                    continue
                body = dict(base, name=f"{rot['name']} ({team_parts[0]['name']} team)",
                            users=[self.uid(m) for m in ms], concurrent_shifts=len(ms))
                self.res("incident_schedule_rotation", slug(name + "__" + rot["name"]), body)
                n_rot += 1
                continue
            if team_parts:
                self.item("team_in_mixed_rotation", f"{s['name']}/{rot['name']}",
                          "A rotation mixes a team with people; incident.io rotations take people only.", rot)
                if self.naive:
                    parts = [p for p in parts if p["type"] != "team"]
                else:
                    continue
            users = ["NOBODY" if p["type"] == "none" else self.uid(p["name"]) for p in parts if p["type"] != "team"]
            if not users:
                continue
            if shift:
                users = users[shift:] + users[:shift]
            body = dict(base, name=rot["name"], users=users)
            self.res("incident_schedule_rotation", slug(name + "__" + rot["name"]), body)
            n_rot += 1
        return sid if n_rot else sid

    # ---- escalations
    def targets(self, rule: dict, t_ack_ok=True) -> tuple[list[dict], dict | None]:
        rec, nt = rule["recipient"], rule["notify_type"]
        if rec["type"] == "user":
            return [{"type": "user", "id": self.uid(rec["name"]), "interruption_level": "high"}], None
        if rec["type"] == "schedule":
            if nt in ("next", "previous"):
                if self.naive:
                    sid = f"${{incident_schedule.{slug(rec['name'])}.id}}"
                    return [{"type": "schedule", "id": sid, "interruption_level": "high"}], None
                # Exact port: a shadow schedule whose rotations run one person ahead (or behind),
                # with no working hours, which is who Opsgenie means by next/previous on-call.
                shift = 1 if nt == "next" else -1
                suffix = " (next on-call)" if nt == "next" else " (previous on-call)"
                if slug(rec["name"] + suffix) not in self.tf["resource"].get("incident_schedule", {}):
                    self.schedule(self.scheds[rec["name"]], shift=shift, suffix=suffix)
                sid = f"${{incident_schedule.{slug(rec['name'] + suffix)}.id}}"
                return [{"type": "schedule", "id": sid, "interruption_level": "high"}], None
            sid = f"${{incident_schedule.{slug(rec['name'])}.id}}"
            return [{"type": "schedule", "id": sid, "interruption_level": "high"}], None
        if rec["type"] == "team":
            ms = self.members(rec["name"], "admin" if nt == "admins" else None)
            return [{"type": "user", "id": self.uid(m), "interruption_level": "high"} for m in ms], None
        raise ValueError(rec)

    def escalation(self, name: str, steps: list[dict], repeat: dict | None) -> str:
        """Opsgenie steps fire at absolute delays; incident.io levels wait time_to_ack each."""
        steps = sorted(steps, key=lambda r: r["delay"])
        notclosed = [s for s in steps if s["condition"] == "if-not-closed"]
        decision = None
        if notclosed and not self.naive:
            decision = self.decisions.get(f"if_not_closed:{name}")
            self.item("if_not_closed", name,
                      "An 'if not closed' step keeps paging after someone acknowledges. In incident.io an acknowledgement stops the escalation.",
                      {"escalation": name, "steps": steps}, options=IF_NOT_CLOSED_OPTIONS)
        delays = sorted({s["delay"] for s in steps})
        nodes = []
        for i, d in enumerate(delays):
            group = [s for s in steps if s["delay"] == d]
            tg = []
            for s in group:
                if (s["condition"] == "if-not-closed" and not self.naive and decision
                        and decision.get("option") in ("separate_path_after_ack", "leave_for_person")):
                    continue  # not in the path: a workflow or a person handles it
                tg += self.targets(s)[0]
            nxt = delays[i + 1] if i + 1 < len(delays) else None
            if nxt is not None:
                wait = (nxt - d) * 60
            elif repeat and repeat.get("count", 0) > 0:
                wait = int(repeat["wait_interval"]) * 60
            else:
                wait = 300
            if not tg:
                nodes.append({"delay": {"delay_seconds": wait}})
                continue
            nodes.append({"level": {"targets": tg, "time_to_ack_seconds": wait, "ack_mode": "first"}})
        if repeat and repeat.get("count", 0) > 0:
            nodes.append({"loop": {"back_to": "start", "times": int(repeat["count"])}})
        if nodes:
            nodes[0]["id"] = "start"
        body = {"name": name, "start": "main", "sequences": {"main": {"nodes": nodes}}}
        if decision and decision.get("option") == "separate_path_after_ack":
            self.notes.append(f"{name}: if-not-closed steps left to a workflow: " + json.dumps(notclosed))
        return self.res("incident_escalation_path", slug(name), body)

    # ---- routing
    def routing(self):
        rules_by_team: dict[str, list] = {}
        for r in self.org["routing_rules"]:
            rules_by_team.setdefault(r["team"], []).append(r)
        self.tf["data"]["incident_rich_text"] = {"opsgenie_forward": {"feature_set": "rich", "markdown": "{{payload.description}}"}}
        src = self.res("incident_alert_source", "opsgenie_forward", {
            "name": "Alerts (parallel run)", "source_type": "http", "title": {"literal": "{{payload.message}}"},
            "description": {"literal": "${data.incident_rich_text.opsgenie_forward.json}"}})
        attr = self.res("incident_alert_attribute", "opsgenie_route", {"name": "Opsgenie route", "type": "String", "array": False})
        team_attr = self.res("incident_alert_attribute", "opsgenie_team", {"name": "Opsgenie team", "type": "String", "array": False})
        js_lines = ["(function (a) {", "  var t = a.team;"]
        keys: list[tuple[str, dict, str | None]] = []  # (key, rule, fallthrough_key)
        overrides = self.decisions.get("regex", {})
        for team, rules in rules_by_team.items():
            rules = sorted(rules, key=lambda x: x["order"])
            js_lines.append(f"  if (t === {json.dumps(team)}) {{")
            for i, r in enumerate(rules):
                k = rule_key(r)
                for c in r["criteria"].get("conditions", []):
                    if c["operation"] == "matches" and not self.naive and needs_model(c["expected_value"]):
                        self.item("java_regex", f"{team}/{r['name']}",
                                  "This Java regex uses syntax JavaScript does not have, so code does not translate it.",
                                  {"pattern": c["expected_value"], "field": c["field"]},
                                  resolved=c["expected_value"] in overrides)
                crit = js_criteria(r["criteria"], self.naive, overrides)
                if self.naive:
                    # every rule is its own route, evaluated independently
                    keys.append((k, r, None))
                    continue
                if r.get("time_restriction"):
                    # Branch on hours inside the escalation: route key carries the fallthrough.
                    rest = rules[i + 1:]
                    js_lines.append(f"    if ({crit}) {{")
                    js_lines.append("      var f = null;")
                    for r2 in rest:
                        if r2.get("time_restriction"):
                            continue
                        js_lines.append(f"      if (f === null && {js_criteria(r2['criteria'], False, overrides)}) f = {json.dumps(rule_key(r2))};")
                    js_lines.append(f"      return {json.dumps(k)} + '|else:' + (f === null ? 'none' : f);")
                    js_lines.append("    }")
                    keys.append((k, r, "dynamic"))
                else:
                    js_lines.append(f"    if ({crit}) return {json.dumps(k)};")
                    keys.append((k, r, None))
            js_lines.append("    return 'none';")
            js_lines.append("  }")
        js_lines += ["  return 'none';", "})($)"]
        if self.naive:
            # naive: the route attribute is a list of every rule that matches
            js_lines = ["(function (a) {", "  var t = a.team, out = [];"]
            for team, rules in rules_by_team.items():
                js_lines.append(f"  if (t === {json.dumps(team)}) {{")
                for r in sorted(rules, key=lambda x: x["order"]):
                    js_lines.append(f"    try {{ if ({js_criteria(r['criteria'], True)}) out.push({json.dumps(rule_key(r))}); }} catch (e) {{}}")
                js_lines.append("  }")
            js_lines += ["  return out.length ? ',' + out.join(',') + ',' : 'none';", "})($)"]
        js = "\n".join(js_lines)
        self.js = js
        self.res("incident_alert_source_attribute", "opsgenie_route", {
            "alert_source_id": src, "alert_attribute_id": attr,
            "expression": {"start_from": "payload", "operation": [{"parse": {"function": js, "as": "String"}}]}})
        self.res("incident_alert_source_attribute", "opsgenie_team", {
            "alert_source_id": src, "alert_attribute_id": team_attr,
            "expression": {"start_from": "payload", "operation": [{"parse": {"function": "$.team", "as": "String"}}]}})

        # One alert route per route key. With the checker's port the route function already
        # picked a single rule, so exactly one route can match an alert.
        emitted_paths: set[str] = set()
        for k, r, fall in keys:
            target = r["notify"]
            if target["type"] == "none":
                continue
            path = self.target_path(target)
            op = "contains" if self.naive else "one_of"
            if fall == "dynamic":
                # one alert route per (rule, fallthrough) pair, each with a working-hours branch
                for k2, r2 in self.fallthroughs(r):
                    wh = slug(k) + "_hours"
                    else_path = self.target_path(r2["notify"]) if (r2 and r2["notify"]["type"] != "none") else None
                    bp = self.hours_branch_path(f"{r['team']}: {r['name']} (else {r2['name'] if r2 else 'nothing'})",
                                                r, path, else_path, wh)
                    self.alert_route(f"{k}|else:{k2}", bp, attr, src, "one_of")
                continue
            self.alert_route(k, path, attr, src, op)

    def fallthroughs(self, rule: dict):
        rules = sorted([r for r in self.org["routing_rules"] if r["team"] == rule["team"]], key=lambda x: x["order"])
        out = [("none", None)]
        for r2 in rules:
            if r2["order"] > rule["order"] and not r2.get("time_restriction"):
                out.append((rule_key(r2), r2))
        return out

    def target_path(self, target: dict) -> str:
        if target["type"] == "schedule":
            name = f"{target['name']} (on-call)"
            if slug(name) not in self.tf["resource"].get("incident_escalation_path", {}):
                self.escalation(name, [{"condition": "if-not-acked", "notify_type": "default", "delay": 0,
                                        "recipient": {"type": "schedule", "name": target["name"]}}], None)
            return f"${{incident_escalation_path.{slug(name)}.id}}"
        esc = next(e for e in self.org["escalations"] if e["name"] == target["name"])
        if slug(esc["name"]) not in self.tf["resource"].get("incident_escalation_path", {}):
            self.escalation(esc["name"], esc["rules"], esc.get("repeat"))
        return f"${{incident_escalation_path.{slug(esc['name'])}.id}}"

    def hours_branch_path(self, name, rule, then_path, else_path, wh_id) -> str:
        tz = rule.get("timezone") or "UTC"
        wins = to_working_intervals(rule["time_restriction"])
        br = {"if": {"working_hours_active": wh_id}, "then": "in_hours"}
        seqs = {"main": {"nodes": [{"branch": br}]},
                "in_hours": {"nodes": [{"escalation_path": {"escalation_path_id": then_path}}]}}
        if else_path:  # without an else, the path ends outside working hours
            br["else"] = "out_of_hours"
            seqs["out_of_hours"] = {"nodes": [{"escalation_path": {"escalation_path_id": else_path}}]}
        body = {"name": name, "start": "main", "sequences": seqs,
                "working_hours": [{"id": wh_id, "name": rule["name"], "timezone": tz, "weekday_intervals": wins}]}
        return self.res("incident_escalation_path", slug(name), body)

    def alert_route(self, key, path, attr, src, op):
        self.res("incident_alert_route", slug(key), {
            "name": key, "enabled": True, "is_private": False,
            "alert_sources": [{"alert_source_id": src, "condition_groups": []}],
            "condition_groups": [{"conditions": [{"subject": f"alert.attributes.{attr}",
                                                  "operation": op,
                                                  "param_bindings": [{"array_value": [{"literal": ("," + key + ",") if op == "contains" else key}]}]}]}],
            "expressions": [],
            "grouping_config": {"default": {"enabled": False}},
            "message_config": {"destinations": []},
            "escalation_config": {"auto_cancel_escalations": True,
                                  "escalation_targets": [{"escalation_paths": {"array_value": [{"literal": path}]}}]},
            "incident_config": {"enabled": False, "condition_groups": []},
        })

    def run(self) -> dict:
        for s in self.org["schedules"]:
            self.schedule(s)
        self.routing()
        return self.tf


IF_NOT_CLOSED_OPTIONS = {
    "treat_as_not_acked": "Port the step as a normal level. It stops once someone acknowledges, so the person it named is no longer paged after an acknowledgement.",
    "separate_path_after_ack": "Leave the step out of the escalation path and add a workflow that pages that person if the alert is still open at the same delay. Needs a workflow the checker does not write.",
    "leave_for_person": "Do not port the step; list it for the team to decide.",
}
