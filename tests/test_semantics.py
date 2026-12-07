"""Hand-worked cases for both engines and the port. Each expected value is worked out
by hand from the Opsgenie docs or the incident.io provider docs, not from the code."""

from datetime import datetime, timedelta, timezone

from occ.incidentio import Workspace, intervals_active, route_keys
from occ.opsgenie import Org, criteria_match, restriction_active
from occ.port import Port, to_working_intervals

UTC = timezone.utc


def t(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def org(**kw):
    base = {"name": "t", "timezone": "UTC", "users": [], "teams": [
        {"name": "ops", "members": [{"username": f"{x}@e.com", "role": "admin" if x == "a" else "user"} for x in "abcd"]}],
        "schedules": [], "escalations": [], "routing_rules": []}
    base.update(kw)
    return base


# ---------------------------------------------------------------- windows

def test_window_across_midnight_maps_one_to_one():
    tr = {"type": "time-of-day", "restrictions": [{"start_hour": 18, "start_min": 0, "end_hour": 9, "end_min": 0}]}
    wis = to_working_intervals(tr)
    assert len(wis) == 7 and wis[0] == {"weekday": "monday", "start_time": "18:00", "end_time": "09:00"}
    assert intervals_active(wis, t("2027-02-01T20:00"), "UTC")          # Mon 20:00
    assert intervals_active(wis, t("2027-02-02T08:59"), "UTC")          # Tue 08:59
    assert not intervals_active(wis, t("2027-02-02T09:00"), "UTC")      # Tue 09:00
    assert not intervals_active(wis, t("2027-02-01T17:59"), "UTC")
    for when in ("2027-02-01T20:00", "2027-02-02T08:59", "2027-02-02T09:00", "2027-02-01T17:59"):
        assert restriction_active(tr, t(when), "UTC") == intervals_active(wis, t(when), "UTC")


def test_whole_days_need_two_halves_because_24_00_is_rejected():
    tr = {"type": "weekday-and-time-of-day", "restrictions": [
        {"start_day": "saturday", "start_hour": 0, "start_min": 0, "end_day": "monday", "end_hour": 0, "end_min": 0}]}
    wis = to_working_intervals(tr)
    assert {"weekday": "saturday", "start_time": "00:00", "end_time": "12:00"} in wis
    assert {"weekday": "sunday", "start_time": "12:00", "end_time": "00:00"} in wis
    assert all(w["end_time"] != "24:00" for w in wis)
    assert intervals_active(wis, t("2027-02-07T23:59"), "UTC")          # Sun 23:59
    assert not intervals_active(wis, t("2027-02-08T00:00"), "UTC")      # Mon 00:00
    naive = to_working_intervals(tr, naive=True)
    assert not intervals_active(naive, t("2027-02-07T23:59"), "UTC")    # the 23:59 shortcut leaves a gap


# ---------------------------------------------------------------- schedules

def sched_org(rot_extra=None):
    rot = {"name": "r", "type": "weekly", "length": 1, "start_date": "2027-01-04T15:00:00Z",
           "participants": [{"type": "user", "name": f"{x}@e.com"} for x in "bcd"]}
    rot.update(rot_extra or {})
    return org(schedules=[{"name": "s", "timezone": "UTC", "team": "ops", "rotations": [rot]}],
               escalations=[{"name": "e", "team": "ops", "rules": [
                   {"condition": "if-not-acked", "notify_type": "default", "delay": 0, "recipient": {"type": "schedule", "name": "s"}},
                   {"condition": "if-not-acked", "notify_type": "next", "delay": 5, "recipient": {"type": "schedule", "name": "s"}}]}],
               routing_rules=[{"team": "ops", "name": "default", "order": 0, "timezone": "UTC", "criteria": {"type": "match-all"},
                               "notify": {"type": "escalation", "name": "e"}}])


def test_weekly_handover_both_engines():
    o = sched_org()
    tf = Port(o).run()
    og, ws = Org(o), Workspace(tf)
    # 2027-01-04 15:00 + 4 weeks = 2027-02-01 15:00 -> index 4 % 3 = 1 -> c
    for when, who in (("2027-02-01T14:59", "b@e.com"), ("2027-02-01T15:00", "c@e.com")):
        assert og.on_call("s", t(when)) == {who}
        assert ws.on_call("s", t(when)) == {who}


def test_next_on_call_is_ported_as_a_shifted_schedule():
    o = sched_org()
    alert = {"team": "ops", "message": "x", "priority": "P3", "tags": [], "details": {}, "_t": t("2027-02-01T16:00")}
    og = Org(o).timeline(alert)
    assert og == [(0, frozenset({"c@e.com"})), (5, frozenset({"d@e.com"}))]
    tf = Port(o).run()
    key = route_keys(Workspace(tf).js, [{k: v for k, v in alert.items() if k != "_t"}])[0]
    assert Workspace(tf).timeline(alert, key) == og
    naive = Workspace(Port(o, naive=True).run())
    nkey = route_keys(naive.js, [{k: v for k, v in alert.items() if k != "_t"}])[0]
    assert naive.timeline(alert, nkey) == [(0, frozenset({"c@e.com"})), (5, frozenset({"c@e.com"}))]


# ---------------------------------------------------------------- routing

RULES = [
    {"team": "ops", "name": "db", "order": 0, "timezone": "UTC",
     "criteria": {"type": "match-any-condition", "conditions": [
         {"field": "tags", "operation": "contains", "expected_value": "db", "not": False},
         {"field": "message", "operation": "matches", "expected_value": "(?i).*postgres.*", "not": False}]},
     "notify": {"type": "escalation", "name": "e1"}},
    {"team": "ops", "name": "p1", "order": 1, "timezone": "UTC",
     "criteria": {"type": "match-all-conditions", "conditions": [
         {"field": "priority", "operation": "equals", "expected_value": "P1", "not": False}]},
     "notify": {"type": "escalation", "name": "e2"}},
]
ESC = [{"name": "e1", "team": "ops", "rules": [{"condition": "if-not-acked", "notify_type": "default", "delay": 0, "recipient": {"type": "user", "name": "a@e.com"}}]},
       {"name": "e2", "team": "ops", "rules": [{"condition": "if-not-acked", "notify_type": "default", "delay": 0, "recipient": {"type": "user", "name": "b@e.com"}}]}]


def test_first_match_wins_in_opsgenie_and_in_the_checked_port():
    o = org(routing_rules=RULES, escalations=ESC)
    alert = {"team": "ops", "message": "Postgres down", "priority": "P1", "tags": ["db"], "details": {}, "_t": t("2027-02-01T10:00")}
    assert Org(o).timeline(alert) == [(0, frozenset({"a@e.com"}))]
    tf = Port(o).run()
    ws = Workspace(tf)
    key = route_keys(ws.js, [{k: v for k, v in alert.items() if k != "_t"}])[0]
    assert ws.timeline(alert, key) == [(0, frozenset({"a@e.com"}))]
    nv = Workspace(Port(o, naive=True).run())
    nkey = route_keys(nv.js, [{k: v for k, v in alert.items() if k != "_t"}])[0]
    assert sorted(nv.timeline(alert, nkey)) == [(0, frozenset({"a@e.com"})), (0, frozenset({"b@e.com"}))]


def test_java_inline_flag_is_translated_and_naive_paste_fails():
    o = org(routing_rules=RULES, escalations=ESC)
    a = {"team": "ops", "message": "POSTGRES replica lag", "priority": "P3", "tags": [], "details": {}}
    assert criteria_match(RULES[0]["criteria"], a)
    assert route_keys(Workspace(Port(o).run()).js, [a]) == ["ops__db_0"]
    assert route_keys(Workspace(Port(o, naive=True).run()).js, [a]) == ["none"]


def test_time_restricted_rule_branches_on_hours_with_the_right_fallthrough():
    rules = [dict(RULES[1], name="day", order=0, criteria={"type": "match-all"},
                  time_restriction={"type": "weekday-and-time-of-day", "restrictions": [
                      {"start_day": d, "start_hour": 9, "start_min": 0, "end_day": d, "end_hour": 17, "end_min": 0}
                      for d in ("monday", "tuesday", "wednesday", "thursday", "friday")]},
                  notify={"type": "escalation", "name": "e1"}),
             dict(RULES[1], name="night", order=1, criteria={"type": "match-all"}, notify={"type": "escalation", "name": "e2"})]
    o = org(routing_rules=rules, escalations=ESC)
    ws = Workspace(Port(o).run())
    for when, who in (("2027-02-01T16:59", "a@e.com"), ("2027-02-01T17:00", "b@e.com"), ("2027-02-06T12:00", "b@e.com")):
        alert = {"team": "ops", "message": "x", "priority": "P3", "tags": [], "details": {}, "_t": t(when)}
        assert Org(o).timeline(alert) == [(0, frozenset({who}))]
        key = route_keys(ws.js, [{k: v for k, v in alert.items() if k != "_t"}])[0]
        assert ws.timeline(alert, key) == [(0, frozenset({who}))]


# ---------------------------------------------------------------- escalation timing

def test_repeat_and_levels_line_up():
    esc = [{"name": "e", "team": "ops", "rules": [
        {"condition": "if-not-acked", "notify_type": "default", "delay": 0, "recipient": {"type": "user", "name": "b@e.com"}},
        {"condition": "if-not-acked", "notify_type": "admins", "delay": 10, "recipient": {"type": "team", "name": "ops"}}],
        "repeat": {"wait_interval": 10, "count": 1}}]
    rules = [{"team": "ops", "name": "d", "order": 0, "timezone": "UTC", "criteria": {"type": "match-all"},
              "notify": {"type": "escalation", "name": "e"}}]
    o = org(routing_rules=rules, escalations=esc)
    alert = {"team": "ops", "message": "x", "priority": "P3", "tags": [], "details": {}, "_t": t("2027-02-01T10:00")}
    want = [(0, frozenset({"b@e.com"})), (10, frozenset({"a@e.com"})), (20, frozenset({"b@e.com"})), (30, frozenset({"a@e.com"}))]
    assert Org(o).timeline(alert) == want
    ws = Workspace(Port(o).run())
    key = route_keys(ws.js, [{k: v for k, v in alert.items() if k != "_t"}])[0]
    assert ws.timeline(alert, key) == want
    # acknowledged after 3 minutes: nothing after the first page
    assert Org(o).timeline(alert, ack_after_min=3) == want[:1]
    assert ws.timeline(alert, key, ack_after=3) == want[:1]
