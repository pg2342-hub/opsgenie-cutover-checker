"""Replay a week of simulated alerts through Opsgenie and through the incident.io Terraform.

For each alert it compares who gets paged, minute by minute, for the first hour:
once with nobody acknowledging, and once with the first person acknowledging
after 3 minutes. A page is a (minute, person) pair, so paging someone twice or
paging a second team shows up as a difference.

Alerts are built from the config itself: for every team, one alert per routing
rule (made to satisfy it), one per pair of rules (to hit overlaps), and a plain
one. Each is sent at every handover, at both edges of every time window (one
minute either side) and every six hours across the week.
"""

from __future__ import annotations

import itertools
from collections import Counter
from datetime import datetime, timedelta

from .incidentio import Workspace, route_keys
from .opsgenie import Org, _field_values, prefill_java
from .port import week_windows
from .timeutil import UTC, parse_ts, period, iso

WEEK_START = datetime(2027, 2, 1, tzinfo=UTC)  # Monday; no DST change in the week for these zones
WEEK_END = WEEK_START + timedelta(days=7)
ACK_AFTER = 3


def satisfy(cond: dict, a: dict) -> dict:
    a = {**a, "tags": list(a["tags"]), "details": dict(a["details"])}
    f, op, v = cond["field"], cond["operation"], cond.get("expected_value", "")
    if cond.get("not"):
        if f == "extra-properties":
            a["details"][cond["key"]] = "staging" if v != "staging" else "dev"
        return a
    if f == "tags":
        a["tags"].append(v if op in ("contains", "equals") else v.replace(".*", "").replace("^", "").replace("$", ""))
    elif f == "priority":
        a["priority"] = v if op == "equals" else "P1"
    elif f == "extra-properties":
        a["details"][cond["key"]] = v
    elif op == "matches":
        sample = {
            "(?i).*postgres.*": "POSTGRES replica lag on db-2",
            "(?i)^\\[batch\\].*": "[Batch] nightly export failed",
            "^db-\\d++\\b.*": "db-42 primary not accepting writes",
            "\\Aetl-[a-z]+\\z": "etl-orders",
            "(?i)disk (?-i)FULL on .*": "Disk FULL on host-17",
            "^api-\\p{Alpha}+ 5\\d\\d.*": "api-checkout 503 from upstream",
            "\\Q[cron]\\E .*": "[cron] billing rollup failed",
        }.get(v, v.replace("(?i)", "").replace(".*", " x ").replace("^", "").replace("$", "").replace("\\", ""))
        a[f] = sample
    elif op == "contains":
        a[f] = f"{v} {a.get(f, '')}".strip()
    elif op == "starts-with":
        a[f] = v + a.get(f, "")
    elif op == "ends-with":
        a[f] = a.get(f, "") + v
    else:
        a[f] = v
    return a


def satisfy_rule(rule: dict, base: dict) -> dict | None:
    cr = rule["criteria"]
    conds = cr.get("conditions") or []
    if cr["type"] == "match-all" or not conds:
        return None
    a = base
    for c in (conds if cr["type"] == "match-all-conditions" else conds[:1]):
        a = satisfy(c, a)
    return a


def payloads_for(team: str, rules: list[dict]) -> list[dict]:
    base = {"team": team, "message": "CPU above 90% on host-17", "priority": "P3", "tags": [], "details": {},
            "source": "datadog", "entity": "host-17", "description": ""}
    sats = [s for s in (satisfy_rule(r, base) for r in sorted(rules, key=lambda x: x["order"])) if s]
    out = [base] + sats
    for x, y in itertools.combinations(sats, 2):
        m = {**x, "tags": sorted(set(x["tags"]) | set(y["tags"])), "details": {**x["details"], **y["details"]}}
        for k in ("message", "priority"):
            if y[k] != base[k]:
                m[k] = y[k] if x[k] == base[k] else x[k]
        out.append(m)
    seen, uniq = set(), []
    for p in out:
        k = repr(sorted((k, repr(v)) for k, v in p.items()))
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def instants_for(org: dict, team: str) -> list[datetime]:
    ts: set[datetime] = set()
    t = WEEK_START
    while t < WEEK_END:
        ts.add(t)
        t += timedelta(hours=6)
    scheds = [s for s in org["schedules"] if s.get("team") == team]
    rules = [r for r in org["routing_rules"] if r["team"] == team]
    for s in scheds:
        for rot in s["rotations"]:
            st = parse_ts(rot["start_date"])
            p = period(rot["type"], rot.get("length", 1))
            if st < WEEK_START:
                k = (WEEK_START - st) // p
                h = st + p * k
            else:
                h = st
            n = 0
            while h < WEEK_END and n < 60:
                for d in (-1, 0, 1):
                    ts.add(h + timedelta(minutes=d))
                h += p
                n += 1
            if rot.get("time_restriction"):
                ts |= edge_instants(rot["time_restriction"], s["timezone"])
    for r in rules:
        if r.get("time_restriction"):
            ts |= edge_instants(r["time_restriction"], r.get("timezone") or "UTC")
    return sorted(x for x in ts if WEEK_START <= x < WEEK_END)


def edge_instants(tr: dict, tz: str) -> set[datetime]:
    from zoneinfo import ZoneInfo
    out = set()
    monday_local = WEEK_START.astimezone(ZoneInfo(tz)).replace(hour=0, minute=0, second=0, microsecond=0)
    monday_local -= timedelta(days=monday_local.weekday())
    for s, e in week_windows(tr):
        for m in (s, e):
            for wk in (0, 1):
                base = monday_local + timedelta(weeks=wk, minutes=m % (7 * 1440))
                for d in (-1, 0, 1):
                    out.add((base + timedelta(minutes=d)).astimezone(UTC))
    return out


def pages(timeline) -> Counter:
    c: Counter = Counter()
    for m, who in timeline:
        for u in who:
            c[(m, u)] += 1
    return c


def classify(og_pages: Counter, io_pages: Counter) -> str:
    if not io_pages and og_pages:
        return "nobody paged in incident.io"
    if io_pages and not og_pages:
        return "paged in incident.io, not in Opsgenie"
    extra = io_pages - og_pages
    missing = og_pages - io_pages
    if extra and any(v > 1 for v in io_pages.values()):
        return "someone paged twice"
    if {u for _, u in extra} and {u for _, u in missing}:
        return "different people paged"
    if extra:
        return "extra pages in incident.io"
    return "missing pages in incident.io"


def replay(org_raw: dict, tf: dict, label: str, max_examples: int = 40) -> dict:
    org = Org(org_raw)
    ws = Workspace(tf)
    alerts = []
    for team in sorted({r["team"] for r in org_raw["routing_rules"]}):
        rules = [r for r in org_raw["routing_rules"] if r["team"] == team]
        for p in payloads_for(team, rules):
            for t in instants_for(org_raw, team):
                alerts.append({**p, "_t": t})
    prefill_java((c["expected_value"], v) for a in alerts for r in org_raw["routing_rules"] if r["team"] == a["team"]
                 for c in r["criteria"].get("conditions") or [] if c["operation"] == "matches"
                 for v in _field_values(a, c))
    keys = route_keys(ws.js, [{k: v for k, v in a.items() if k != "_t"} for a in alerts])
    results = {"alerts": 0, "scenarios": 0, "same": 0, "different": 0, "by_cause": Counter(), "by_team": Counter(),
               "examples": [], "examples_by_cause": {}, "route_errors": sum(1 for k in keys if k.startswith("ERROR"))}
    for a, key in zip(alerts, keys):
        results["alerts"] += 1
        for ack in (None, ACK_AFTER):
            results["scenarios"] += 1
            og = pages(org.timeline(a, 60, ack))
            io = pages(ws.timeline(a, key, 60, ack))
            if og == io:
                results["same"] += 1
                continue
            results["different"] += 1
            cause = classify(og, io)
            results["by_cause"][cause] += 1
            results["by_team"][a["team"]] += 1
            ebc = results["examples_by_cause"].setdefault(cause, [])
            if len(results["examples"]) < max_examples or (len(ebc) < 3 and not any(e["team"] == a["team"] for e in ebc)):
                ex = {
                    "team": a["team"], "at": iso(a["_t"]), "ack_after_min": ack,
                    "alert": {k: v for k, v in a.items() if k not in ("_t",)},
                    "route_key": key, "cause": cause,
                    "opsgenie": sorted([m, u] for (m, u), n in og.items() for _ in range(n)),
                    "incident_io": sorted([m, u] for (m, u), n in io.items() for _ in range(n)),
                }
                if len(results["examples"]) < max_examples:
                    results["examples"].append(ex)
                if len(ebc) < 3 and not any(e["team"] == a["team"] for e in ebc):
                    ebc.append(ex)
    results["by_cause"] = dict(results["by_cause"])
    results["by_team"] = dict(results["by_team"])
    results["label"] = label
    return results
