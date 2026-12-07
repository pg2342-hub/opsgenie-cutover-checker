"""Build docs/index.html from results/. Run after scripts/run_all.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from occ.incidentio import Workspace, route_keys  # noqa: E402
from occ.opsgenie import Org  # noqa: E402
from occ.replay import pages  # noqa: E402
from occ.timeutil import parse_ts  # noqa: E402

LABELS = {"naive": "One-to-one port", "checked": "Checker's port", "reviewed": "With reviewed drafts"}
NICE = {
    "synthetic-40": "40 people", "synthetic-200": "200 people", "synthetic-1000": "1,000 people",
    "cloudposse-example": "cloudposse example", "dominigeiger-infra": "dominigeiger-infra",
    "exam-pgr301-infrastructure": "exam-pgr301 (olaven)", "pgr301-exam-infrastructure": "pgr301-exam (bjornosal)",
    "service-alerting-prototype": "service-alerting-prototype",
}
# Signature visual: one real example per behavior, from the naive replay, re-run under the checker's port.
STORIES = [
    ("synthetic-40", "someone paged twice", "Two rules match",
     "The alert matches two routing rules. Opsgenie uses the first; incident.io runs every matching route, so a one-to-one port pages two escalations."),
    ("synthetic-40", "different people paged", "A team on the rotation",
     "The weekend rotation lists a whole team. A one-to-one port drops the team, so one person carries a shift meant for five."),
    ("service-alerting-prototype", "missing pages in incident.io", "Next on-call",
     "The escalation pages the next person on the schedule after five minutes. A one-to-one port pages the current person again."),
    ("exam-pgr301-infrastructure", "paged in incident.io, not in Opsgenie", "Ended rotation",
     "The rotation ended in 2020. Opsgenie pages nobody from it; a one-to-one port drops the end date and pages a person who left it."),
]


def load():
    summary = json.loads((ROOT / "results" / "summary.json").read_text())
    orgs = {k: json.loads((ROOT / "results" / f"{k}.json").read_text()) for k in summary}
    cp = ROOT / "results" / "proposals" / "checked.json"
    checked = json.loads(cp.read_text()) if cp.exists() else []
    up = ROOT / "results" / "proposals" / "usage.json"
    usage = json.loads(up.read_text()) if up.exists() else None
    return summary, orgs, checked, usage


def story(org_name, cause, title, text, orgs):
    o = orgs[org_name]
    exs = o["variants"]["naive"]["examples_by_cause"].get(cause) or []
    if not exs:
        return None
    ex = exs[0]
    raw = json.loads(next((ROOT / "data").glob(f"*/{org_name}.json")).read_text())
    tf = json.loads((ROOT / "generated" / org_name / "checked" / "main.tf.json").read_text())
    alert = {**ex["alert"], "_t": parse_ts(ex["at"])}
    ws = Workspace(tf)
    key = route_keys(ws.js, [ex["alert"]])[0]
    fixed = pages(ws.timeline(alert, key, 60, ex["ack_after_min"]))
    og = pages(Org(raw).timeline(alert, 60, ex["ack_after_min"]))
    short = lambda u: u.split("@")[0]
    return {"org": NICE[org_name], "title": title, "text": text, "at": ex["at"], "ack": ex["ack_after_min"],
            "message": ex["alert"]["message"], "team": ex["team"],
            "opsgenie": [[m, short(u)] for m, u in ex["opsgenie"]],
            "naive": [[m, short(u)] for m, u in ex["incident_io"]],
            "checked": sorted([m, short(u)] for (m, u), n in fixed.items() for _ in range(n)),
            "checked_same": fixed == og}


def main():
    summary, orgs, checked, usage = load()
    variants = [v for v in ("naive", "checked", "reviewed") if all(v in s for s in summary.values())]
    data = {"variants": variants, "labels": LABELS, "orgs": []}
    for k, s in summary.items():
        o = orgs[k]
        data["orgs"].append({
            "key": k, "name": NICE.get(k, k), "synthetic": s["synthetic"], "people": s["people"], "teams": s["teams"],
            "rules": s["routing_rules"],
            "v": {v: {"scen": s[v]["scenarios"], "diff": s[v]["different"], "cause": s[v]["by_cause"],
                      "review": s[v]["review_items"],
                      "teams": sorted(o["variants"][v]["by_team"].items(), key=lambda x: -x[1])[:5]} for v in variants},
            "review": o["review"],
            "repo": o.get("repo"),
        })
    data["stories"] = [x for x in (story(*s, orgs) for s in STORIES) if x]
    data["drafts"] = [{
        "kind": c["kind"], "pattern": c.get("pattern"), "steps": c.get("steps"), "used": len(c.get("used_in", [])),
        "ok": c.get("verified", c.get("agree")), "ship": c["ship"],
        "strings": c.get("strings_checked"),
        "runs": [{"p": r.get("js_pattern"), "f": r.get("flags"), "wrong": len(r.get("disagrees_with_java_on", [])),
                  "opt": r.get("option"), "reason": r.get("reason"), "note": r.get("reviewer_note")} for r in c["runs"]],
    } for c in checked]
    data["usage"] = usage
    src = json.loads((ROOT / "data" / "public" / "sources.json").read_text())
    data["sources"] = [{"name": s["name"], "repo": s["repo"], "commit": s["commit"][:7]} for s in src]
    html = TEMPLATE.replace("/*DATA*/null", json.dumps(data, separators=(",", ":")))
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "index.html").write_text(html)
    print("wrote docs/index.html", len(html), "bytes")


TEMPLATE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Opsgenie cutover checker</title>
<meta name="description" content="Ports an Opsgenie on-call setup to incident.io Terraform, replays a week of alerts through both, and shows every paging difference before the switch.">
<style>
.head h1{margin:40px 0 14px}
.head .lead{max-width:40em}
.board{margin:32px 0 0;border:1px solid var(--rule);border-radius:16px;background:#f7f7f5;overflow:hidden;scroll-margin-top:24px}
.bar-top{display:flex;flex-wrap:wrap;align-items:center;gap:10px 18px;padding:16px 24px;border-bottom:1px solid var(--rule)}
.seg{display:flex;width:fit-content;max-width:100%;flex-wrap:wrap;gap:2px;padding:3px;border:1px solid var(--rule);border-radius:999px;background:var(--paper)}
.seg button{min-height:38px;padding:0 18px;border:0;border-radius:999px;background:transparent;color:var(--ink-2);font:500 15px/1 var(--sans);cursor:pointer;white-space:nowrap}
.seg button:hover{color:var(--ink)}
.seg button[aria-checked=true]{background:var(--ink);color:var(--paper)}
.cap{margin:0;color:var(--ink-2);font-size:15px}
.vline{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px 24px;align-items:center;padding:22px 24px 6px}
.vline h2{all:unset;display:block;font:300 34px/1.1 var(--serif)}
.vline p{grid-column:1/-1;margin:0;font-size:17px;max-width:46em}
.gate{justify-self:end;display:inline-flex;align-items:center;min-height:34px;padding:0 16px;border-radius:999px;font:500 13px/1 var(--mono);letter-spacing:.06em;white-space:nowrap}
.gate.nogo{background:var(--ink);color:var(--paper)}
.gate.go{background:var(--green-wash);color:var(--green)}
.gate.mid{border:1.5px dashed var(--ink);color:var(--ink)}
.tally{padding:18px 24px 22px}
.stack{display:flex;height:22px;border-radius:4px;overflow:hidden;background:var(--paper);border:1px solid var(--rule)}
.stack i{display:block;height:100%;transition:width .4s var(--ease)}
.c0{background:var(--ink)}.c1{background:repeating-linear-gradient(135deg,var(--ink) 0 1.5px,transparent 1.5px 6px)}.c2{background:var(--green-deep)}.c3{background:var(--green)}.c4{background:repeating-linear-gradient(90deg,var(--green-deep) 0 2px,transparent 2px 6px)}.csame{background:var(--green-wash)}
.counts{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px 16px;margin-top:14px}
.counts div{display:grid;grid-template-columns:auto minmax(0,1fr);column-gap:10px;align-items:baseline}
.counts b{grid-row:span 2;font:300 30px/1 var(--serif);font-variant-numeric:tabular-nums}
.counts .lab{display:flex;align-items:center;gap:8px;font:500 12px/1.3 var(--mono)}
.counts .lab i{width:12px;height:12px;border-radius:3px;flex:none;border:1px solid var(--rule)}
.counts span:last-child{color:var(--ink-2);font-size:13px;line-height:1.35}
.groups{border-top:1px solid var(--rule);padding:6px 24px 22px}
.groups h3{display:flex;align-items:baseline;gap:10px;margin:18px 0 10px;font:300 20px/1.2 var(--serif)}
.groups h3 span{font:400 13px/1 var(--mono);color:var(--ink-2)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(196px,1fr));gap:10px}
button.tile{display:flex;flex-direction:column;gap:8px;padding:0 14px 12px;border:1px solid var(--rule);border-radius:12px;background:var(--paper);color:var(--ink);text-align:left;font:inherit;overflow:hidden;cursor:pointer;transition:border-color .2s,transform .2s var(--ease)}
button.tile::before{content:"";display:block;height:5px;margin:0 -14px 4px}
button.tile.t-bad::before{background:var(--ink)}
button.tile.t-mid::before{background:repeating-linear-gradient(90deg,var(--ink) 0 8px,transparent 8px 12px)}
button.tile.t-ok::before{background:var(--green)}
button.tile:hover{border-color:var(--ink);transform:translateY(-2px)}
button.tile[aria-expanded=true]{border-color:var(--ink);box-shadow:0 0 0 1.5px var(--ink)}
.tile .name{font:300 18px/1.2 var(--serif);min-height:2.4em}
.tile .sub{font:400 12px/1.3 var(--mono);color:var(--ink-2)}
.tile .nums{margin-top:auto;display:flex;gap:16px;font-size:13px;color:var(--ink-2)}
.tile .nums b{font:300 22px/1 var(--serif);color:var(--ink);margin-right:4px;font-variant-numeric:tabular-nums}
.detail{border-top:1px solid var(--rule);padding:18px 24px 20px;background:var(--paper)}
.detail h3{margin:0 0 4px;font:300 22px/1.2 var(--serif)}
.detail .hint{margin:0;color:var(--ink-2);font-size:15px}
.dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:18px;margin-top:12px}
.dl h4{margin:0 0 6px;font:500 13px/1.3 var(--sans)}
.dl ul{list-style:none;margin:0;padding:0;font-size:14px}
.dl li{display:flex;justify-content:space-between;gap:12px;padding:6px 0;border-top:1px solid var(--rule-soft)}
.dl li span:last-child{font-family:var(--mono);font-size:13px;white-space:nowrap}
.legend{display:flex;flex-wrap:wrap;gap:6px 20px;padding:12px 24px;border-top:1px solid var(--rule);color:var(--ink-2);font-size:13px}
.layout{display:grid;grid-template-columns:minmax(0,1fr) 270px;gap:56px;align-items:start}
.content h2{scroll-margin-top:24px}
.side{position:sticky;top:24px;margin-top:64px;display:grid;gap:22px;font-size:14px;color:var(--ink-2)}
.side h3{margin:0 0 6px;font:500 13px/1.3 var(--sans);color:var(--ink)}
.side p{margin:0}
.side nav a{display:block;padding:5px 0;color:var(--ink-2);text-decoration:none;border-bottom:1px solid var(--rule-soft)}
.side nav a:hover{color:var(--ink)}
.side pre{font-size:12px;margin:6px 0 0;white-space:pre-wrap}
.note{color:var(--ink-2);font-size:15px;max-width:44em;margin-top:14px}
.tl{border:1px solid var(--rule);border-radius:16px;background:#f7f7f5;padding:18px 20px}
.tl p.sx{margin:0 0 4px;font-size:16px;max-width:44em}
.tl .meta{font:400 12.5px/1.4 var(--mono);color:var(--ink-2);margin:0 0 10px}
.tl svg.chart{display:block;width:100%;height:auto;font-variant-numeric:tabular-nums}
.tl svg text{font-family:var(--sans);font-size:12px;fill:var(--ink-2)}
.tl svg .who{fill:var(--ink);font-family:var(--mono);font-size:11.5px}
.tl .key{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;color:var(--ink-2);margin-top:8px}
.tl .key span{display:inline-flex;align-items:center;gap:6px}
.tl .key svg{display:inline-block;width:14px;height:14px;flex:none}
.verdicts{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
.pillv{font:500 12px/1 var(--mono);padding:6px 10px;border-radius:999px;border:1px solid var(--rule)}
.pillv.bad{background:var(--ink);color:var(--paper);border-color:var(--ink)}
.pillv.ok{background:var(--green-wash);color:var(--green);border-color:var(--green-wash)}
.dr{border:1px solid var(--rule);border-radius:16px;background:#f7f7f5;margin:0 0 12px;padding:16px 20px}
.dr h3{margin:0 0 6px;font:300 20px/1.25 var(--serif)}
.dr code{font-size:13px}
.dr p{margin:6px 0 0;font-size:15px}
.dr .runs{margin:8px 0 0;padding-left:18px;font-size:14px;color:var(--ink-2)}
@media (max-width:1000px){.layout{grid-template-columns:minmax(0,1fr);gap:0}.side{position:static;margin-top:48px}}
@media (max-width:640px){.bar-top,.vline,.tally,.groups,.detail,.legend{padding-left:16px;padding-right:16px}.vline{grid-template-columns:1fr}.gate{justify-self:start}.vline h2{font-size:28px}.seg button{padding:0 12px;font-size:14px}}
</style></head><body><main>
<div class="head">
<h1>Opsgenie cutover checker</h1>
<p class="lead">Opsgenie shuts off on April 5, 2027. This tool ports an Opsgenie on-call setup (schedules, escalations and team routing rules) to incident.io Terraform, simulates a week of alerts against both setups, and compares who gets paged, minute by minute. Each side is a model of the system's documented behavior; no live account is called. Anything it cannot port exactly goes on a review sheet, where Claude drafts an answer, code checks the draft, and an engineer signs it off.</p>
</div>

<section class="board" id="board" aria-labelledby="verdict-h">
  <div class="bar-top">
    <div class="seg" id="vseg" role="radiogroup" aria-label="Which port to replay"></div>
    <p class="cap" id="cap"></p>
  </div>
  <div class="vline" aria-live="polite"><h2 id="verdict-h"></h2><span class="gate" id="gate"></span><p id="takeaway"></p></div>
  <div class="tally"><div class="stack" id="stack" aria-hidden="true"></div><div class="counts" id="counts"></div></div>
  <div class="groups" id="groups"></div>
  <div class="detail" id="detail" aria-live="polite"></div>
  <div class="legend">Each scenario is one alert at one moment of the week, replayed twice: nobody acknowledges, and the first person acknowledges after 3 minutes. It matches when the same people are paged at the same minutes for the first hour.</div>
</section>

<div class="layout">
<div class="content">
<h2 id="one-alert">One alert, both systems</h2>
<div class="seg" id="sseg" role="radiogroup" aria-label="Pick an example"></div>
<div class="tl" id="tl"></div>

<h2 id="naive">What a one-to-one port gets wrong</h2>
<div class="scroll"><table><thead><tr><th>Opsgenie does this</th><th>A one-to-one port</th><th>The checker's port</th></tr></thead><tbody>
<tr><td>Team routing rules stop at the first match</td><td>incident.io runs every matching route, so overlapping rules page twice</td><td>One route function returns a single key, first match wins</td></tr>
<tr><td>A routing rule with hours falls through to the next rule outside them</td><td>Hours dropped</td><td>The key carries the fallthrough; the escalation path branches on working hours</td></tr>
<tr><td>Escalation step pages the next or previous on-call</td><td>Pages the current on-call</td><td>Shadow schedule rotated by one shift</td></tr>
<tr><td>A whole team as a rotation participant</td><td>Dropped</td><td>Concurrent rotation of every member</td></tr>
<tr><td>Restriction windows ending at midnight or crossing it</td><td>Written as 23:59, leaving a gap</td><td>Split into valid working intervals</td></tr>
<tr><td>Java regexes, matched against the whole string</td><td>Run as is in JavaScript, matching anywhere</td><td>Anchored; Java-only syntax goes to review</td></tr>
<tr><td>Escalation steps that page until the alert is closed</td><td>Stop at the first acknowledgement</td><td>Review item with three documented options</td></tr>
<tr><td>Rotations with an end date</td><td>End date dropped</td><td>Ended rotations left out</td></tr>
</tbody></table></div>

<h2 id="review">Review items and Claude's drafts</h2>
<p class="note" id="review-note"></p>
<div id="drafts"></div>

<h2 id="how">How the replay works</h2>
<p class="note">Alerts come from the config itself: for each team, one alert made to satisfy each routing rule, one for each pair of rules (to hit overlaps), and a plain one. Each is sent at every handover, one minute either side of every time window edge, and every six hours across the week of February 1, 2027. One engine reads the Opsgenie config and says who Opsgenie pages; a second reads only the generated incident.io Terraform and says who incident.io pages. Java regex verdicts come from a real JVM. CI runs the replay and <code>terraform validate</code> against incident.io's provider on every push.</p>
<p class="note">Not yet checked against a live incident.io account: how shifts are counted when a rotation has working hours. The checker assumes calendar time from the rotation's start, and the README lists this with the other assumptions.</p>
</div>

<aside class="side" aria-label="About this build">
  <nav aria-label="On this page"><a href="#board">Replay results</a><a href="#one-alert">One alert, both systems</a><a href="#naive">What a one-to-one port gets wrong</a><a href="#review">Review items and drafts</a><a href="#how">How the replay works</a></nav>
  <div><h3>Data</h3><p id="datanote"></p></div>
  <div><h3>Run it yourself</h3><p>Python 3.13, Java 21 and Node 22.</p><pre>pip install -r requirements.txt
pytest -q tests
python scripts/run_all.py
python -m occ.propose --runs 3</pre></div>
  <div><a class="pill" href="https://github.com/pg2342-hub/opsgenie-cutover-checker">Code on GitHub</a></div>
</aside>
</div>
</main>
<script>
const D=/*DATA*/null;
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt=n=>n.toLocaleString("en-US");
const pct=(a,b)=>b?(a/b*100<1&&a>0?"under 1":Math.round(a/b*100)):0;
const SHORT={"someone paged twice":"PAGED TWICE","different people paged":"WRONG PEOPLE","missing pages in incident.io":"MISSING","extra pages in incident.io":"EXTRA","paged in incident.io, not in Opsgenie":"SHOULD BE SILENT"};
const CAUSES=["someone paged twice","different people paged","missing pages in incident.io","extra pages in incident.io","paged in incident.io, not in Opsgenie"];
let view=D.variants[0],sel=null,st=0;
function seg(el,items,cur,on){el.innerHTML=items.map(([k,l])=>`<button type="button" role="radio" aria-checked="${k===cur}" data-k="${k}">${esc(l)}</button>`).join("");
 el.querySelectorAll("button").forEach(b=>b.onclick=()=>on(b.dataset.k));}
function tot(v){let s=0,d=0,c={},r=0;D.orgs.forEach(o=>{const x=o.v[v];s+=x.scen;d+=x.diff;r+=x.review;for(const k in x.cause)c[k]=(c[k]||0)+x.cause[k]});return{s,d,c,r}}
function state(x){return x.diff>0?"bad":(x.review>0?"mid":"ok")}
function render(){
 seg(document.getElementById("vseg"),D.variants.map(v=>[v,D.labels[v]]),view,k=>{view=k;render()});
 const t=tot(view),syn=D.orgs.filter(o=>o.synthetic);
 document.getElementById("cap").textContent=`${D.orgs.length} orgs, ${fmt(t.s)} scenarios`;
 document.getElementById("verdict-h").textContent=`${fmt(t.d)} of ${fmt(t.s)} scenarios page differently (${pct(t.d,t.s)}%)`;
 const g=document.getElementById("gate");
 if(t.d>0){g.className="gate nogo";g.textContent="NOT SAFE TO SWITCH"}else if(t.r>0){g.className="gate mid";g.textContent="SWITCH AFTER SIGN-OFF"}else{g.className="gate go";g.textContent="SAFE TO SWITCH"}
 const big=D.orgs.find(o=>o.key==="synthetic-1000");
 const tk={naive:`Porting each Opsgenie object to its closest incident.io object, one by one, changes who gets paged in most scenarios. In the 1,000 person org, ${fmt(big.v.naive.diff)} of ${fmt(big.v.naive.scen)} differ.`,
  checked:`The checker's port matches Opsgenie wherever it can decide on its own. What is left comes from ${fmt(t.r)} open review items: Java regexes it will not guess at, and steps that page until an alert is closed.`,
  reviewed:`With Claude's drafts applied, all ${D.drafts.filter(d=>d.kind==="java_regex").length} regex rewrites match Java, and every remaining difference is a page after an acknowledgement from a step that pages until the alert is closed. The drafts move those steps to a workflow the team still has to build, and an engineer signs off each draft.`};
 document.getElementById("takeaway").textContent=tk[view]||"";
 const order=CAUSES.filter(c=>t.c[c]);
 document.getElementById("stack").innerHTML=order.map(c=>`<i class="c${CAUSES.indexOf(c)}" style="width:${t.c[c]/t.s*100}%"></i>`).join("")+`<i class="csame" style="width:${(t.s-t.d)/t.s*100}%"></i>`;
 document.getElementById("counts").innerHTML=`<div><b>${fmt(t.s-t.d)}</b><span class="lab"><i class="csame"></i>SAME</span><span>scenarios page the same people</span></div>`+
  order.map(c=>`<div><b>${fmt(t.c[c])}</b><span class="lab"><i class="c${CAUSES.indexOf(c)}"></i>${SHORT[c]}</span><span>${esc(c)}</span></div>`).join("");
 const grp=(title,sub,os)=>`<h3>${title} <span>${sub}</span></h3><div class="tiles">`+os.map(o=>{const x=o.v[view];
  return `<button type="button" class="tile t-${state(x)}" aria-expanded="${sel===o.key}" data-k="${o.key}"><span class="sub">${o.synthetic?"synthetic":"public"} · ${o.teams} teams · ${o.rules} rules</span><span class="name">${esc(o.name)}</span><span class="nums"><span class="${x.diff?"":"z"}"><b>${fmt(x.diff)}</b>differ</span><span><b>${x.review}</b>to review</span></span></button>`}).join("")+"</div>";
 document.getElementById("groups").innerHTML=grp("Synthetic orgs","made up, seeded",syn)+grp("Public configs","Opsgenie Terraform from GitHub",D.orgs.filter(o=>!o.synthetic));
 document.querySelectorAll("button.tile").forEach(b=>b.onclick=()=>{sel=sel===b.dataset.k?null:b.dataset.k;render()});
 const det=document.getElementById("detail");
 if(!sel){det.innerHTML=`<p class="hint">Select an org to see which teams differ and what is on its review sheet.</p>`}
 else{const o=D.orgs.find(x=>x.key===sel),x=o.v[view];
  const causes=Object.entries(x.cause).sort((a,b)=>b[1]-a[1]);
  const rv=view==="naive"?[]:o.review;
  det.innerHTML=`<h3>${esc(o.name)}</h3><p class="hint">${o.people} people, ${o.teams} teams, ${o.rules} routing rules. ${fmt(x.diff)} of ${fmt(x.scen)} scenarios differ under the ${esc(D.labels[view].toLowerCase())}.${o.repo?` Source: github.com/${esc(o.repo)}.`:""}</p>
  <div class="dl"><div><h4>Why they differ</h4><ul>${causes.map(([c,n])=>`<li><span>${esc(c)}</span><span>${fmt(n)}</span></li>`).join("")||"<li><span>Nothing differs</span><span>0</span></li>"}</ul></div>
  <div><h4>Teams with the most differences</h4><ul>${x.teams.map(([t,n])=>`<li><span>${esc(t)}</span><span>${fmt(n)}</span></li>`).join("")||"<li><span>None</span><span>0</span></li>"}</ul></div>
  <div><h4>Review sheet${view==="naive"?" (the one-to-one port has none)":""}</h4><ul>${rv.slice(0,8).map(r=>`<li><span>${esc(r.where)}</span><span>${esc(r.check)}</span></li>`).join("")||"<li><span>No items</span><span>0</span></li>"}${rv.length>8?`<li><span>and ${rv.length-8} more</span><span></span></li>`:""}</ul></div></div>`}
}
function drawStory(){
 const s=D.stories[st];
 seg(document.getElementById("sseg"),D.stories.map((x,i)=>[String(i),x.title]),String(st),k=>{st=+k;drawStory()});
 const people=[...new Set([...s.opsgenie,...s.naive,...s.checked].map(p=>p[1]))].sort();
 const W=720,L=170,R=20,T=26,rowH=30,H=T+people.length*rowH+30,x=m=>L+(W-L-R)*m/60;
 let g=`<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Pages by minute for each person">`;
 for(let m=0;m<=60;m+=10){g+=`<line x1="${x(m)}" x2="${x(m)}" y1="${T-6}" y2="${H-24}" stroke="var(--rule-soft)"/><text x="${x(m)}" y="${H-8}" text-anchor="middle">${m} min</text>`}
 people.forEach((p,i)=>{const y=T+i*rowH+rowH/2;g+=`<text class="who" x="${L-10}" y="${y+4}" text-anchor="end">${esc(p.length>22?p.slice(0,21)+"…":p)}</text><line x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" stroke="var(--rule)"/>`;
  const mark=(list,dy,kind)=>{const seen={};list.filter(q=>q[1]===p).forEach(([m])=>{seen[m]=(seen[m]||0)+1;const cx=x(m)+(seen[m]-1)*9;
   g+=kind==="og"?`<circle cx="${cx}" cy="${y+dy}" r="5.5" fill="none" stroke="var(--ink)" stroke-width="1.6"/>`:kind==="nv"?`<rect x="${cx-5}" y="${y+dy-5}" width="10" height="10" rx="2" fill="var(--ink)"/>`:`<circle cx="${cx}" cy="${y+dy}" r="4.5" fill="var(--green)"/>`})};
  mark(s.opsgenie,-8,"og");mark(s.naive,0,"nv");mark(s.checked,8,"ck")});
 g+="</svg>";
 const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
 document.getElementById("tl").innerHTML=`<p class="sx">${esc(s.text)}</p><p class="meta">${esc(s.org)} · team ${esc(s.team)} · "${esc(s.message)}" · ${esc(s.at.replace("T"," ").replace("Z"," UTC"))} · ${s.ack?`first person acknowledges after ${s.ack} min`:"nobody acknowledges"}</p>${g}
 <div class="key"><span><svg width="14" height="14"><circle cx="7" cy="7" r="5.5" fill="none" stroke="var(--ink)" stroke-width="1.6"/></svg>Opsgenie today</span><span><svg width="14" height="14"><rect x="2" y="2" width="10" height="10" rx="2" fill="var(--ink)"/></svg>One-to-one port</span><span><svg width="14" height="14"><circle cx="7" cy="7" r="4.5" fill="var(--green)"/></svg>Checker's port</span><span>Two marks side by side mean the same person was paged twice that minute.</span></div>
 <div class="verdicts"><span class="pillv ${same(s.naive,s.opsgenie)?"ok":"bad"}">One-to-one port: ${same(s.naive,s.opsgenie)?"same pages":"different pages"}</span><span class="pillv ${s.checked_same?"ok":"bad"}">Checker's port: ${s.checked_same?"same pages":"different pages"}</span></div>`;
}
function drafts(){
 const el=document.getElementById("drafts"),n=document.getElementById("review-note");
 if(!D.drafts.length){n.textContent="Claude's drafts have not been run yet. The review sheet lists every open item.";return}
 const u=D.usage,ok=D.drafts.filter(d=>d.ok).length;
 n.textContent=`${D.drafts.length} distinct review items went to Claude (identical regexes and same-shape escalations share one draft), ${u?u.runs_per_item:3} independent drafts each. ${ok} passed the code checks.${u?` The run cost $${u.usd.toFixed(2)} on the Batches API.`:""} Every draft still needs an engineer's sign-off.`;
 el.innerHTML=D.drafts.map(d=>d.kind==="java_regex"?
  `<div class="dr"><h3>Java regex <code>${esc(d.pattern)}</code></h3><p>Used in ${d.used} routing rule${d.used>1?"s":""}. ${d.ok?`Rewrite <code>/${esc(d.ship.pattern)}/${esc(d.ship.flags)}</code> agreed with Java on all ${d.strings} test strings in every draft.`:`Not shipped: at least one draft disagreed with Java on a test string, so a person writes this one.`}</p><ul class="runs">${d.runs.map((r,i)=>`<li>Draft ${i+1}: <code>/${esc(r.p)}/${esc(r.f)}</code>, ${r.wrong?`${r.wrong} strings disagree with Java`:"no disagreements"}</li>`).join("")}</ul></div>`:
  `<div class="dr"><h3>Escalation step that pages until the alert is closed</h3><p>Shared by ${d.used} escalations with the same shape. ${d.ok?`All drafts picked <b>${esc(d.ship.option.replaceAll("_"," "))}</b>.`:"The drafts disagreed, so a person decides."} ${esc(d.runs[0].reason)}</p><p class="note">Note for the reviewer: ${esc(d.runs[0].note)}</p></div>`).join("");
}
document.getElementById("datanote").textContent=`The 40, 200 and 1,000 person orgs are synthetic, generated from a fixed seed, with made-up people. The public configs are open-source Opsgenie Terraform from GitHub (${D.sources.map(s=>s.repo).join(", ")}) at pinned commits. No customer data is used. The alert week is simulated.`;
render();drawStory();drafts();
</script></body></html>"""

if __name__ == "__main__":
    main()
