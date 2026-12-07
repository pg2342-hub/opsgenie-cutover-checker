"""Three synthetic Opsgenie organisations (40, 200 and 1,000 people).

Everything here is invented and labelled synthetic. The shapes follow Opsgenie's
Terraform provider and API fields (schedules, rotations, time restrictions,
escalations, team routing rules). Each team is built from one of six patterns
seen in real on-call setups, so the bigger orgs repeat the same hard cases at
scale instead of inventing new ones.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

FIRST = ["ava", "ben", "chloe", "dev", "ella", "finn", "gia", "hugo", "isla", "jack", "kira", "leo",
         "maya", "noah", "omar", "pia", "quinn", "ravi", "sara", "theo", "uma", "vik", "wren", "xena",
         "yusuf", "zoe", "amir", "bea", "cal", "dina", "eli", "fay", "gus", "hana", "ivan", "jade",
         "kai", "lena", "milo", "nina"]
LAST = ["adler", "bose", "costa", "diaz", "ekwueme", "fischer", "garcia", "haddad", "ito", "jensen",
        "kowalski", "lopez", "mehta", "nakamura", "okafor", "patel", "quist", "rossi", "singh", "tanaka",
        "ueda", "varga", "weber", "xu", "yilmaz", "zhang", "brennan", "chen"]

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday"]


class People:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.used: set[str] = set()
        self.users: list[dict] = []

    def new(self, tz: str) -> str:
        while True:
            u = f"{self.rng.choice(FIRST)}.{self.rng.choice(LAST)}"
            if u not in self.used:
                break
            u = f"{u}{len(self.used)}"
            if u not in self.used:
                break
        self.used.add(u)
        email = f"{u}@example.com"
        self.users.append({"username": email, "full_name": u.replace(".", " ").title(), "timezone": tz})
        return email


def user(p):
    return {"type": "user", "name": p}


def rot(name, kind, length, start, participants, tr=None):
    r = {"name": name, "type": kind, "length": length, "start_date": start, "participants": participants}
    if tr:
        r["time_restriction"] = tr
    return r


def tod(sh, sm, eh, em):
    return {"type": "time-of-day", "restrictions": [
        {"start_hour": sh, "start_min": sm, "end_hour": eh, "end_min": em}]}


def weekdays(sh, eh):
    return {"type": "weekday-and-time-of-day", "restrictions": [
        {"start_day": d, "start_hour": sh, "start_min": 0, "end_day": d, "end_hour": eh, "end_min": 0}
        for d in WEEKDAYS]}


def esc_rule(delay, rtype, name, notify="default", cond="if-not-acked"):
    return {"condition": cond, "notify_type": notify, "delay": delay,
            "recipient": {"type": rtype, "name": name}}


def route(team, name, order, criteria, notify, tz, tr=None):
    r = {"team": team, "name": name, "order": order, "timezone": tz, "criteria": criteria, "notify": notify}
    if tr:
        r["time_restriction"] = tr
    return r


def cond(field, op, value="", neg=False, key=None):
    c = {"field": field, "operation": op, "expected_value": value, "not": neg}
    if key:
        c["key"] = key
    return c


DEFAULT = {"type": "match-all"}


# ------------------------------------------------------------------ team patterns
# Each returns (team, schedules, escalations, routing_rules). `t` is the team slug.

def p_basic(t, ppl, tz, rng, size):
    m = [ppl.new(tz) for _ in range(size)]
    admin = m[0]
    hand = rng.choice(["14:00", "15:00", "16:00", "17:00"])
    start = f"2026-11-02T{hand}:00Z"
    sched = {"name": f"{t}-oncall", "timezone": tz, "team": t, "rotations": [
        rot("primary", "weekly", 1, start, [user(x) for x in m[1:]]),
        rot("secondary", "weekly", 1, f"2026-11-09T{hand}:00Z", [user(x) for x in reversed(m[1:])]),
    ]}
    esc = {"name": f"{t}-escalation", "team": t, "rules": [
        esc_rule(0, "schedule", f"{t}-oncall"),
        esc_rule(10, "team", t, "admins"),
    ], "repeat": {"wait_interval": 10, "count": 1, "reset_recipient_states": False, "close_alert_after_all": False}}
    rules = [route(t, "default", 0, DEFAULT, {"type": "escalation", "name": esc["name"]}, tz)]
    return {"name": t, "members": [{"username": x, "role": "admin" if x == admin else "user"} for x in m]}, [sched], [esc], rules


def p_bizhours(t, ppl, tz, rng, size):
    m = [ppl.new(tz) for _ in range(size)]
    day, night = m[1: size // 2 + 1], m[size // 2 + 1:]
    sched = {"name": f"{t}-oncall", "timezone": tz, "team": t, "rotations": [
        rot("business-hours", "daily", 1, "2026-11-02T14:00:00Z", [user(x) for x in day], weekdays(9, 18)),
        # 18:00 to 09:00 crosses midnight: the window has to be split in incident.io.
        rot("after-hours", "weekly", 1, "2026-11-02T23:00:00Z", [user(x) for x in night], tod(18, 0, 9, 0)),
    ]}
    esc = {"name": f"{t}-escalation", "team": t, "rules": [
        esc_rule(0, "schedule", f"{t}-oncall"),
        esc_rule(15, "user", m[0]),
    ]}
    rules = [route(t, "default", 0, DEFAULT, {"type": "escalation", "name": esc["name"]}, tz)]
    return {"name": t, "members": [{"username": x, "role": "admin" if x == m[0] else "user"} for x in m]}, [sched], [esc], rules


def p_routing(t, ppl, tz, rng, size):
    """Ordered rules that overlap: Opsgenie stops at the first match."""
    m = [ppl.new(tz) for _ in range(size)]
    sched = {"name": f"{t}-oncall", "timezone": tz, "team": t, "rotations": [
        rot("primary", "weekly", 1, "2026-11-02T15:00:00Z", [user(x) for x in m[2:]]),
    ]}
    db = {"name": f"{t}-db-escalation", "team": t, "rules": [
        esc_rule(0, "user", m[1]), esc_rule(5, "schedule", f"{t}-oncall")]}
    main = {"name": f"{t}-escalation", "team": t, "rules": [
        esc_rule(0, "schedule", f"{t}-oncall"), esc_rule(10, "user", m[0])]}
    svc = rng.choice(["checkout", "ledger", "search", "billing", "auth"])
    rules = [
        route(t, "ignore test alerts", 0,
              {"type": "match-all-conditions", "conditions": [cond("message", "contains", "[test]")]},
              {"type": "none"}, tz),
        route(t, "database", 1,
              {"type": "match-any-condition", "conditions": [
                  cond("tags", "contains", "db"),
                  cond("message", "matches", rng.choice(["(?i).*postgres.*", "^db-\\d++\\b.*", "(?i)disk (?-i)FULL on .*", "^api-\\p{Alpha}+ 5\\d\\d.*"]))]},
              {"type": "escalation", "name": db["name"]}, tz),
        route(t, "urgent", 2,
              {"type": "match-all-conditions", "conditions": [cond("priority", "equals", "P1")]},
              {"type": "escalation", "name": main["name"]}, tz),
        route(t, f"{svc} non-prod", 3,
              {"type": "match-all-conditions", "conditions": [
                  cond("tags", "contains", f"service:{svc}"),
                  cond("extra-properties", "equals", "prod", neg=True, key="env")]},
              {"type": "none"}, tz),
        route(t, "default", 4, DEFAULT, {"type": "escalation", "name": main["name"]}, tz),
    ]
    return {"name": t, "members": [{"username": x, "role": "admin" if x == m[0] else "user"} for x in m]}, [sched], [db, main], rules


def p_followsun(t, ppl, tz, rng, size):
    regions = [("americas", "America/New_York"), ("emea", "Europe/London"), ("apac", "Asia/Singapore")]
    m = [ppl.new(rtz) for _, rtz in regions for _ in range(max(2, size // 3))]
    per = len(m) // 3
    rots = []
    # Restrictions are in the schedule's timezone (UTC here): 00-08, 08-16, 16-24.
    for i, (r, _) in enumerate(regions):
        group = m[i * per:(i + 1) * per]
        sh, eh = [(0, 8), (8, 16), (16, 0)][i]
        rots.append(rot(r, "weekly", 1, "2026-11-02T00:00:00Z", [user(x) for x in group], tod(sh, 0, eh, 0)))
    sched = {"name": f"{t}-oncall", "timezone": "UTC", "team": t, "rotations": rots}
    esc = {"name": f"{t}-escalation", "team": t, "rules": [
        esc_rule(0, "schedule", f"{t}-oncall"),
        esc_rule(5, "schedule", f"{t}-oncall", "next"),
        esc_rule(15, "team", t, "admins"),
    ]}
    rules = [route(t, "default", 0, DEFAULT, {"type": "escalation", "name": esc["name"]}, "UTC")]
    return {"name": t, "members": [{"username": x, "role": "admin" if j == 0 else "user"} for j, x in enumerate(m)]}, [sched], [esc], rules


def p_daytime_route(t, ppl, tz, rng, size):
    """A time-restricted routing rule: daytime pages the app team, nights go to a smaller rota."""
    m = [ppl.new(tz) for _ in range(size)]
    day = {"name": f"{t}-day", "timezone": tz, "team": t, "rotations": [
        rot("day", "daily", 1, "2026-11-02T14:00:00Z", [user(x) for x in m[1:size - 2]])]}
    night = {"name": f"{t}-night", "timezone": tz, "team": t, "rotations": [
        rot("night", "weekly", 1, "2026-11-02T22:00:00Z", [user(x) for x in m[size - 3:]])]}
    e_day = {"name": f"{t}-day-escalation", "team": t, "rules": [
        esc_rule(0, "schedule", f"{t}-day"), esc_rule(5, "user", m[0])]}
    e_night = {"name": f"{t}-night-escalation", "team": t, "rules": [
        esc_rule(0, "schedule", f"{t}-night"), esc_rule(10, "user", m[0])]}
    rules = [
        route(t, "working hours", 0, DEFAULT, {"type": "escalation", "name": e_day["name"]}, tz, weekdays(9, 17)),
        route(t, "default", 1, DEFAULT, {"type": "escalation", "name": e_night["name"]}, tz),
    ]
    return {"name": t, "members": [{"username": x, "role": "admin" if x == m[0] else "user"} for x in m]}, [day, night], [e_day, e_night], rules


def p_odd(t, ppl, tz, rng, size, leads_team):
    """The long tail: a team as a rotation participant, an empty slot, 'next' on-call,
    if-not-closed, and a 12-hour hourly rotation."""
    m = [ppl.new(tz) for _ in range(size)]
    sched = {"name": f"{t}-oncall", "timezone": tz, "team": t, "rotations": [
        rot("12h", "hourly", 12, "2026-11-02T13:00:00Z", [user(x) for x in m[1:4]] + [{"type": "none"}]),
        # Weekend cover by the leads team, Saturday 00:00 to Monday 00:00.
        rot("weekend leads", "weekly", 1, "2026-11-02T05:00:00Z", [{"type": "team", "name": leads_team}],
            {"type": "weekday-and-time-of-day", "restrictions": [
                {"start_day": "saturday", "start_hour": 0, "start_min": 0,
                 "end_day": "monday", "end_hour": 0, "end_min": 0}]}),
    ]}
    esc = {"name": f"{t}-escalation", "team": t, "rules": [
        esc_rule(0, "schedule", f"{t}-oncall"),
        esc_rule(5, "schedule", f"{t}-oncall", "next"),
        esc_rule(30, "user", m[0], cond="if-not-closed"),
    ]}
    rules = [
        route(t, "batch jobs", 0,
              {"type": "match-all-conditions", "conditions": [cond("message", "matches", rng.choice(["(?i)^\\[batch\\].*", "\\Aetl-[a-z]+\\z", "\\Q[cron]\\E .*"]))]},
              {"type": "schedule", "name": f"{t}-oncall"}, tz),
        route(t, "default", 1, DEFAULT, {"type": "escalation", "name": esc["name"]}, tz),
    ]
    return {"name": t, "members": [{"username": x, "role": "admin" if x == m[0] else "user"} for x in m]}, [sched], [esc], rules


PATTERNS = ["routing", "bizhours", "daytime_route", "odd", "basic", "followsun"]
TEAM_WORDS = ["platform", "payments", "web", "data", "mobile", "identity", "search", "infra", "billing",
              "growth", "ledger", "risk", "messaging", "storage", "network", "api", "edge", "ml",
              "checkout", "catalog", "fraud", "notifications", "reporting", "devex", "security", "ads",
              "maps", "media", "partners", "support"]


def build_org(name: str, people: int, seed: int, tz_pool: list[str]) -> dict:
    rng = random.Random(seed)
    ppl = People(rng)
    teams, schedules, escalations, rules = [], [], [], []
    leads = [ppl.new(tz_pool[0]) for _ in range(4)]
    teams.append({"name": "leads", "members": [{"username": x, "role": "admin"} for x in leads]})
    i = 0
    while len(ppl.users) < people:
        left = people - len(ppl.users)
        size = min(left, rng.randint(6, 9))
        if size < 6:
            # top up the last team instead of making a tiny one
            last = teams[-1]
            for _ in range(left):
                last["members"].append({"username": ppl.new(tz_pool[0]), "role": "user"})
            break
        pat = PATTERNS[i % len(PATTERNS)]
        word = TEAM_WORDS[i % len(TEAM_WORDS)]
        t = word if i < len(TEAM_WORDS) else f"{word}-{i // len(TEAM_WORDS) + 1}"
        tz = tz_pool[i % len(tz_pool)]
        fn = {"basic": p_basic, "bizhours": p_bizhours, "routing": p_routing, "followsun": p_followsun,
              "daytime_route": p_daytime_route}.get(pat)
        if fn:
            team, s, e, r = fn(t, ppl, tz, rng, size)
        else:
            team, s, e, r = p_odd(t, ppl, tz, rng, size, "leads")
        teams.append(team)
        schedules += s
        escalations += e
        rules += r
        i += 1
    return {"name": name, "source": "synthetic", "timezone": tz_pool[0], "users": ppl.users, "teams": teams,
            "schedules": schedules, "escalations": escalations, "routing_rules": rules}


ORGS = [
    ("synthetic-40", 40, 40, ["America/New_York"]),
    ("synthetic-200", 200, 200, ["America/Chicago", "America/Los_Angeles", "Europe/London"]),
    ("synthetic-1000", 1000, 1000, ["America/New_York", "America/Los_Angeles", "Europe/London", "Europe/Berlin"]),
]


def main(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    for name, n, seed, tzs in ORGS:
        org = build_org(name, n, seed, tzs)
        (out / f"{name}.json").write_text(json.dumps(org, indent=1) + "\n")
        print(name, len(org["users"]), "people,", len(org["teams"]), "teams,",
              len(org["schedules"]), "schedules,", len(org["routing_rules"]), "routing rules")


if __name__ == "__main__":
    main(Path(__file__).resolve().parents[1] / "data" / "synthetic")
