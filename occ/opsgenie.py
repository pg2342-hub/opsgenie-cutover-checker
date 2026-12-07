"""Opsgenie semantics, written from Opsgenie's documented behaviour.

This is the "before" side of the replay. It reads the normalised config (see
occ/load_public.py and occ/synth.py) and answers three questions:

* who is on call for a schedule at a minute,
* which routing rule an alert hits (first match wins, in rule order),
* who gets notified, and when, as an escalation runs.

Assumptions are listed in README.md under "Opsgenie semantics assumed". The
first day of a real migration replaces them with the customer's own Opsgenie
"who is on call" and alert log exports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .timeutil import minute_of_week, parse_ts, period, local

DAY_INDEX = {d: i for i, d in enumerate(
    ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])}


# ---------------------------------------------------------------- restrictions

def restriction_active(tr: dict | None, dt: datetime, tz: str) -> bool:
    """True when the time restriction lets the rotation (or rule) apply at dt."""
    if not tr:
        return True
    rs = tr.get("restrictions") or []
    if tr["type"] == "time-of-day":
        l = local(dt, tz)
        m = l.hour * 60 + l.minute
        for r in rs:
            s = r["start_hour"] * 60 + r["start_min"]
            e = r["end_hour"] * 60 + r["end_min"]
            if s < e and s <= m < e:
                return True
            if s > e and (m >= s or m < e):  # window crosses midnight
                return True
            if s == e:  # Opsgenie treats an empty window as the whole day
                return True
        return False
    if tr["type"] == "weekday-and-time-of-day":
        m = minute_of_week(dt, tz)
        for r in rs:
            s = DAY_INDEX[r["start_day"]] * 1440 + r["start_hour"] * 60 + r["start_min"]
            e = DAY_INDEX[r["end_day"]] * 1440 + r["end_hour"] * 60 + r["end_min"]
            if s < e and s <= m < e:
                return True
            if s > e and (m >= s or m < e):  # wraps past Sunday midnight
                return True
        return False
    raise ValueError(f"unknown restriction type {tr['type']}")


# ---------------------------------------------------------------- org wrapper

@dataclass
class Org:
    raw: dict

    def __post_init__(self):
        r = self.raw
        self.teams = {t["name"]: t for t in r["teams"]}
        self.schedules = {s["name"]: s for s in r["schedules"]}
        self.escalations = {e["name"]: e for e in r["escalations"]}
        self.rules_by_team: dict[str, list] = {}
        for rule in r["routing_rules"]:
            self.rules_by_team.setdefault(rule["team"], []).append(rule)
        for rules in self.rules_by_team.values():
            rules.sort(key=lambda x: x["order"])

    # ---- people
    def team_members(self, team: str, role: str | None = None) -> set[str]:
        t = self.teams.get(team)
        if not t:
            return set()
        return {m["username"] for m in t["members"] if role is None or m.get("role") == role}

    def expand(self, participant: dict) -> set[str]:
        if participant["type"] == "user":
            return {participant["name"]}
        if participant["type"] == "team":  # assumption A3: every member of the team
            return self.team_members(participant["name"])
        return set()  # "none" leaves the slot empty

    # ---- schedules
    def rotation_slot(self, rot: dict, dt: datetime, offset: int = 0) -> dict | None:
        start = parse_ts(rot["start_date"])
        if dt < start:
            return None
        if rot.get("end_date") and dt >= parse_ts(rot["end_date"]):
            return None
        p = period(rot["type"], rot.get("length", 1))
        k = int((dt - start) // p) + offset
        parts = rot["participants"]
        if not parts:
            return None
        return parts[k % len(parts)]

    def on_call(self, schedule: str, dt: datetime) -> set[str]:
        s = self.schedules[schedule]
        out: set[str] = set()
        for rot in s["rotations"]:
            if not restriction_active(rot.get("time_restriction"), dt, s["timezone"]):
                continue
            slot = self.rotation_slot(rot, dt)
            if slot:
                out |= self.expand(slot)
        return out

    def on_call_shifted(self, schedule: str, dt: datetime, offset: int) -> set[str]:
        """notify_type next (+1) or previous (-1): the participant one shift away,
        in every rotation, ignoring time restrictions (assumption A5)."""
        s = self.schedules[schedule]
        out: set[str] = set()
        for rot in s["rotations"]:
            slot = self.rotation_slot(rot, dt, offset)
            if slot:
                out |= self.expand(slot)
        return out

    # ---- routing
    def route(self, alert: dict, dt: datetime) -> dict | None:
        for rule in self.rules_by_team.get(alert["team"], []):
            tz = rule.get("timezone") or self.raw.get("timezone", "UTC")
            if not restriction_active(rule.get("time_restriction"), dt, tz):
                continue
            if criteria_match(rule["criteria"], alert):
                return rule
        return None

    # ---- notifications
    def recipients(self, rule: dict, dt: datetime) -> set[str]:
        rec = rule["recipient"]
        nt = rule["notify_type"]
        if rec["type"] == "user":
            return {rec["name"]}
        if rec["type"] == "schedule":
            if nt == "next":
                return self.on_call_shifted(rec["name"], dt, 1)
            if nt == "previous":
                return self.on_call_shifted(rec["name"], dt, -1)
            return self.on_call(rec["name"], dt)
        if rec["type"] == "team":
            if nt == "admins":
                return self.team_members(rec["name"], "admin")
            return self.team_members(rec["name"])  # default/users/all: assumption A4
        raise ValueError(rec)

    def timeline(self, alert: dict, horizon_min: int = 60, ack_after_min: int | None = None):
        """[(minute offset, frozenset(users))] for one alert.

        ack_after_min: the first person paged acknowledges after this many minutes.
        if-not-acked rules stop then; if-not-closed rules keep going.
        """
        t0 = alert["_t"]
        rule = self.route(alert, t0)
        if rule is None or rule["notify"]["type"] == "none":
            return []
        target = rule["notify"]
        if target["type"] == "schedule":
            steps = [{"condition": "if-not-acked", "notify_type": "default", "delay": 0,
                      "recipient": {"type": "schedule", "name": target["name"]}}]
            repeat = None
        else:
            esc = self.escalations[target["name"]]
            steps = sorted(esc["rules"], key=lambda r: r["delay"])
            repeat = esc.get("repeat")
        out: list[tuple[int, frozenset]] = []
        cycle = max(s["delay"] for s in steps)
        cycles = 1
        if repeat and repeat.get("count", 0) > 0:
            cycle = cycle + repeat["wait_interval"]
            cycles = 1 + repeat["count"]
        acked_at = None
        for c in range(cycles):
            base = c * cycle
            for s in steps:
                m = base + s["delay"]
                if m > horizon_min:
                    continue
                if acked_at is not None and m >= acked_at and s["condition"] == "if-not-acked":
                    continue
                who = self.recipients(s, t0 + timedelta(minutes=m))
                if who:
                    out.append((m, frozenset(who)))
                    if ack_after_min is not None and acked_at is None:
                        acked_at = m + ack_after_min
        return sorted(out, key=lambda x: (x[0], sorted(x[1])))


# ---------------------------------------------------------------- criteria

def _field_values(alert: dict, cond: dict) -> list:
    f = cond["field"]
    if f == "tags":
        return list(alert.get("tags", []))
    if f == "extra-properties":
        d = alert.get("details", {})
        return [d[cond["key"]]] if cond.get("key") in d else []
    if f == "priority":
        return [alert.get("priority", "P3")]
    v = alert.get(f)
    return [] if v is None else [v]


PRIO = {"P1": 1, "P2": 2, "P3": 3, "P4": 4, "P5": 5}


def condition_match(cond: dict, alert: dict) -> bool:
    op = cond["operation"]
    exp = cond.get("expected_value", "")
    vals = _field_values(alert, cond)
    if cond["field"] == "extra-properties" and op in ("contains-key", "contains-value"):
        d = alert.get("details", {})
        hit = (exp in d) if op == "contains-key" else (exp in d.values())
    elif op == "is-empty":
        hit = len(vals) == 0 or all(v == "" for v in vals)
    elif op == "equals":
        hit = any(v == exp for v in vals)
    elif op == "equals-ignore-whitespace":
        hit = any("".join(v.split()) == "".join(exp.split()) for v in vals)
    elif op == "contains":
        # For tags, "contains" means one of the tags is the value (assumption A6).
        hit = any(v == exp for v in vals) if cond["field"] == "tags" else any(exp in v for v in vals)
    elif op == "starts-with":
        hit = any(v.startswith(exp) for v in vals)
    elif op == "ends-with":
        hit = any(v.endswith(exp) for v in vals)
    elif op == "matches":
        hit = any(java_match(exp, v) for v in vals)
    elif op in ("greater-than", "less-than") and cond["field"] == "priority":
        # Opsgenie: P1 is the highest priority, so "greater than P3" means P1 or P2.
        p = PRIO[exp]
        hit = any((PRIO[v] < p) if op == "greater-than" else (PRIO[v] > p) for v in vals)
    else:
        raise ValueError(f"unsupported operation {op} on {cond['field']}")
    return (not hit) if cond.get("not") else hit


def criteria_match(criteria: dict, alert: dict) -> bool:
    t = criteria["type"]
    if t == "match-all":
        return True
    conds = criteria.get("conditions") or []
    if t == "match-all-conditions":
        return all(condition_match(c, alert) for c in conds)
    if t == "match-any-condition":
        return any(condition_match(c, alert) for c in conds)
    raise ValueError(t)


JAVA_VERDICTS: dict[tuple[str, str], bool] = {}


def prefill_java(pairs) -> None:
    """Opsgenie evaluates regexes with Java's String.matches. Verdicts come from a
    real JVM (tools/RegexCheck.java), fetched in one batch before a replay."""
    from .javaregex import java_matches
    todo = sorted({pv for pv in pairs if pv not in JAVA_VERDICTS})
    for pv, out in zip(todo, java_matches(todo)):
        JAVA_VERDICTS[pv] = out == "true"  # a pattern Java rejects matches nothing


def java_match(pattern: str, value: str) -> bool:
    if (pattern, value) not in JAVA_VERDICTS:
        prefill_java([(pattern, value)])
    return JAVA_VERDICTS[(pattern, value)]
