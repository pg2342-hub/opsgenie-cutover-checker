# opsgenie-cutover-checker

Opsgenie stops working on April 5, 2027. Teams moving their on-call to incident.io can bring schedules and escalation policies over with the built-in importer, but routing rules, notification criteria and time restrictions do not come across, and those are where pages go missing.

This tool ports a whole Opsgenie setup (schedules, rotations, escalations, team routing rules) to incident.io Terraform, then replays a week of alerts through both and diffs who gets paged, minute by minute. Anything it cannot port exactly becomes a review item. Claude drafts an answer for two kinds of review item, code checks each draft, and an engineer signs off before anything is applied.

**Demo:** https://pranavgudise.dev/opsgenie-cutover-checker/

## What the replay found

<!-- RESULTS -->

## How it works

1. **Load.** Public Opsgenie Terraform configs from GitHub at pinned commits (`data/public/sources.json`), plus three synthetic orgs of 40, 200 and 1,000 people (`occ/synth.py`, seeded). The synthetic orgs are made up and labeled as such everywhere.
2. **Port.** `occ/port.py` writes incident.io Terraform JSON (provider v7). It also writes a naive one-to-one port for comparison, the way a quick script would.
3. **Replay.** `occ/replay.py` builds alerts from the config itself (one per routing rule, one per pair of rules to hit overlaps, and a plain one) and sends each at every handover, at both edges of every time window and every six hours across the week of Feb 1, 2027. Two scenarios per alert: nobody acknowledges, and the first person acknowledges after 3 minutes. `occ/opsgenie.py` says who Opsgenie would page; `occ/incidentio.py` reads the generated Terraform on its own and says who incident.io would page.
4. **Review.** `occ/propose.py` sends the open review items to Claude through the Message Batches API. Every draft is checked by code before it counts.
5. **Sign-off.** `results/review/<org>.csv` lists every review item with its draft, the check result, and an empty `signed_off_by` column.

## What a one-to-one port gets wrong

| Opsgenie behavior | What goes wrong in a naive port | What the checker does |
|---|---|---|
| Team routing rules are first-match | incident.io alert routes all run, so an alert matching two rules pages two escalations | One route function returns a single key, first-match, and routes match on that key |
| Routing rules with a time restriction fall through to the next rule outside their hours | The hours get dropped | The key carries the fallthrough and a wrapper escalation path branches on working hours |
| "Next" or "previous" on-call | Pages the current on-call | A shadow schedule rotated by one shift |
| A team as a rotation participant | Gets dropped | A concurrent rotation of every member |
| Restriction windows that end at midnight or cross it | Written as 23:59, a one-minute gap | Split into valid working intervals |
| Java regexes in conditions | Run as-is in JavaScript, which has different syntax and matches anywhere in the string | Anchored to the whole string; Java-only syntax goes to review |
| "If not closed" escalation steps | Treated as "if not acked" | Review item with three documented options |
| Rotations with an end date | End date dropped, so people who left the rotation get paged | Ended rotations skipped |

## Where Claude comes in

Two review item kinds go to Claude (`claude-opus-5-5`, adaptive thinking, structured JSON output, one cached system prompt, Batches API).

- **Java regex rewrites.** Claude writes a JavaScript pattern and test strings. Code runs the original with Java's `String.matches` in a real JVM (`tools/RegexCheck.java`) and the rewrite with `RegExp.test` in Node, on Claude's strings, the replay strings and a fixed list of near misses. A rewrite ships only if all three independent drafts agree with Java on every string.
- **"If not closed" steps.** Claude picks one of the documented options and writes a note for the engineer. If the three drafts disagree, the item goes to a person.

Escalations with the same shape share one draft, and identical regexes are drafted once.

## Run it

```
pip install -r requirements.txt        # needs Java 21 and Node 22 on PATH
pytest -q tests                        # hand-worked cases for both engines
python scripts/run_all.py              # port and replay every org, no API calls
python -m occ.propose --runs 3         # Claude drafts (needs ANTHROPIC_API_KEY)
```

CI runs the tests, the full replay and `terraform validate` on the generated config on every push. The `propose` workflow is manual.

## Assumptions to confirm on a real account

- **A3.** A team used as a rotation participant means every member of the team is on call at once.
- **A4.** When a routing rule notifies a team directly, Opsgenie pages the team's members.
- **A5.** "Next" and "previous" on-call use the next or previous shift in every rotation and ignore time restrictions.
- **A6.** A tags condition with "contains" means one of the tags equals the value.
- Opsgenie's on-call for a schedule is the union across its rotations.
- incident.io counts shifts from `first_interval_starts_at` in calendar time even when working intervals are set. The plan is to confirm this on a free workspace with a probe rotation before relying on it.

## Data

Synthetic orgs are generated and contain made-up people (`@example.com`). Public configs are open-source Terraform from GitHub at the commits in `data/public/sources.json`; the converted copies are in `data/public/`. No customer data is used.
