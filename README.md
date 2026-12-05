# CHA-BAGAN OPS AI

An incident platform for the Kolapata Pay service mesh, built for the AI Builders Hackathon 2026.

It follows one pipeline: **Observe → Attribute → Decide → Remediate → Verify**. Part I and Part II are built:

- **Observe** answers "is the service really failing for users, and how fast?"
- **Attribute** answers "what exactly caused it?" An AI model reads the evidence and proposes the cause; fixed rules check the proposal, and a person confirms.
- **Decide** answers "how bad is it, and is it safe to fix?" Severity and blast radius, then a fix plan checked by a safety gate.
- **Remediate** runs an allowed or approved fix once, on a simulated cluster, with an audit record.
- **Verify** measures the traffic after the fix; only a measured recovery lets a person close the incident.

Part II adds:
- 72-hour SLOs and cause-finding over four change sources;
- fixes through Git;
- a bounded agent behind code guardrails;
- real telemetry through an OpenTelemetry Collector;
- the platform watching itself;
- two API copies behind a load balancer.

**Documents:**
- [docs/EVIDENCE.md](docs/EVIDENCE.md): the rules of evidence, with every result and its raw run.
- [docs/PATTERNS.md](docs/PATTERNS.md): the architecture check.
- [docs/adr/](docs/adr/): the decisions.
- [docs/C4.md](docs/C4.md): the context and container diagrams.

## What works now

**Observe**

- Loads the organizers' scenarios (A–H, as written and corrected) into a SQLite database: requests, metric series, logs, trace spans, change history and the service list.
- Calculates the **user-visible error rate**, leaving out canary traffic, mesh rate-limited requests and retries.
- Shows what each exclusion removed, and what the error rate would be without it.
- Reports the traffic it leaves out: **canary health**, **shed rate** and **retry load**, checked against the mesh's own counters.
- Lists the services that have no user-visible indicator, with their internal metrics.
- Calculates the **burn rate** over a long and a short window, for each tier of the alert ladder.
- Calculates the same error rate a **second way, from the metric counters alone** (the edge counters split by
  their `rollout` and `status` labels, and the mesh's retry counters), and shows both results side by side with any difference flagged.
- Reads every number (objective, exclusions, ladder, counter names) from [config/slo.yaml](config/slo.yaml).

**Attribute**

- An AI model reads the logs, trace spans, metrics and change history, and proposes what failed and why (see [The AI step](#the-ai-step)).
- Tells apart the failures that look alike: connection pool overflow, no healthy upstream, an error from the upstream itself,
  rate limiting, exhausted retries and a crashing pod.
- Names the **cause**: the object, the field, the old and new value, and the commit (or remediation) that changed it.
- Backs every cause with at least one metric series, one log line and one trace span. Each one opens to show the stored record.
- Lists what it **ruled out**, for example "the upstream is down", and what is **still unknown**.
- **Declines** when the evidence is not enough, and names the evidence that is missing. It never blames the nearest service.
- Picks the cause by how the failure works, not by which change is newest. No service name, record id or commit is written in the code.

**Incidents**

- **Replay** a scenario from the Incidents page. The platform runs Observe and Attribute on it and decides by itself whether it is an incident.
  A firing ladder tier opens one (tiers 1–2 page a human, tiers 3–4 raise a ticket). A failing canary or a crashing pod opens one as a ticket even without budget burn.
- Replaying the same failure while its incident is open adds to that incident instead of opening a duplicate.
  The same failure after closure opens a new incident linked to the old one.
- Each incident has one of the ten statuses of the statement. Only the allowed moves are possible; any other is refused and the incident keeps its status.
- Every change is a **history event** (who, which role, when, the status move and a note). The incident is rebuilt from its events,
  so the page and the history always agree. Everything is kept in SQLite and survives a refresh or a restart.
- Unknown incidents, datasets and accounts are reported as not found, never swapped for a known one.

**Your answer to the cause**

The platform's cause is only a proposal until a person answers it on the incident page (or with `POST /api/incidents/{id}/attribution`):

- **Confirm** it, **correct** it (name another change, with the reason and at least one ruled-out alternative), or **decline** it and send the incident back to review.
- In review, name the cause yourself, or **ask the platform to try again** (for example after the model was down).
- A named cause must be in the change history with exactly those values. The platform's account can never confirm its own cause.

**Damage and severity**

- **Blast radius:** the smallest unit that holds the failures (one pod, one canary subset, one route, or the calls to one dependency),
  the services the failure passes through to reach users (read from the traces), and the failing routes with counts.
  Services that only sit nearby are listed as left out, with the reason.
- **Internal against user-visible:** from the mesh's retry counters, the failed-attempt rate, attempts per failed request and the load amplification.
  The error budget is always charged on the user-visible rate.
- **Severity** from the statement's table, with the reason and the page threshold: SEV-1 when a paging tier fires,
  SEV-2 when the failures are confined to a subset, SEV-3 with no user-visible failure, UNATTRIBUTED when no cause is supported.
  A person can change it with a reason (`PATCH /api/incidents/{id}`); after that the platform leaves it alone.

**The fix plan**

Once a person has confirmed the cause, **Plan the fix** builds a plan from the recovery ladder
(retry with backoff, refresh, circuit-break, fall back, roll back, quarantine, escalate), least invasive first.
Each action states whether it is idempotent, whether and how it can be undone, and how far it reaches.

Every action then goes through the **safety gate**, a chain of separate checks; each answer names its check:

| Check | Holds or refuses when |
|---|---|
| human-change | a person changed the target less than 30 minutes ago (holds, naming the author and the age) |
| emergency-change | the commit message matches `^EMERGENCY-` (holds) |
| self-heal-controller | a GitOps controller with self-heal owns the target, so a direct change would be undone (refuses, with the evidence of both writers) |
| idempotency | the action may take effect twice or cannot be undone (holds) |
| blast-radius | the action reaches further than the incident (holds) |
| approval | any check above held: a person with the right role must approve |

A held action waits for **Approve** or **Reject** (with a reason). A refused action cannot be approved: the incident escalates
with its evidence, and a person takes it over with **Take ownership and resume planning**. A fix that already failed
(scenario H) is not tried again. The model's reading of the change's intent is shown, but the checks decide.
The hold time, the emergency pattern and who counts as a person are in [config/safety.yaml](config/safety.yaml).

**Running a fix**

- **Run this action** on an allowed or approved action (or `POST /api/incidents/{id}/actions` with an `idempotency_key`).
  The request and the status change are saved together in one transaction, in an outbox; a worker then applies it to a
  **simulated cluster** (no real cluster is touched).
- Each run is checked first: if the live value is not what the plan saw, nothing is changed; if it already holds the new value,
  nothing is applied again.
- The audit record shows the action, who asked, who approved, the evidence behind it, the outcome, and every value before and after.
- **The same key again** applies nothing, returns the first outcome and is recorded as `action_replayed`, even after the incident moved on.
- Refusals are recorded and have their own codes: `APPROVAL_REQUIRED`, `RECENT_HUMAN_CHANGE` (with the person and the age of the change),
  `REFUSED_BY_GUARD` and `WRONG_STATUS`.

**Verifying and closing**

- After an action, the simulated cluster produces the **next window** of traffic: failures the action removed come back as
  successes, the rest stay. The platform measures it with the same R1 calculation. It counts as recovered at or below the
  burn rate in `config/safety.yaml` (1.0 by default).
- **Recovered:** `recovery_verified` is recorded and a person may **close** the incident. The closure records the recovery and the
  **error budget the incident used** (scenario A: 1.64%, 4,260 failed requests), and it survives a restart.
- **Not recovered:** the incident stays open and goes back to planning. A second fix that fails, or a fix that removed the cause
  while the failures continue, **escalates** with the evidence instead of trying again.
- A closure with no measured recovery is **refused and recorded** (`VERIFICATION_REQUIRED`). Only a person can close.
- **Reopen** puts the incident back to attribution; the first closure stays in the history.
- The platform's own status (`GET /api/health`) and history stay readable while a monitored service is fully down (scenario H).

**The agent (Part II, R15)**

- **Start the agent** on an incident. It works in a loop, observe → choose one tool → act through it → record the step,
  using only typed tools: `query_metrics`, `query_logs`, `get_trace`, `list_changes`, `get_revision`, `propose_attribution`,
  `propose_plan`, `ask_operator`, `apply_simulated_action` and `open_revert_pr`. Write tools dry-run unless told otherwise.
  The agent never writes incident state; its tools call the same commands a person uses, through the same safety gate.
- **Who chooses the next tool** is set in `config/agent.yaml` (`agent.policy`): `rules` (a fixed playbook, no model cost;
  the AI reads the evidence inside `propose_attribution`), `llm` (the model chooses each step; one paid call per step, cached
  and within the hourly limit), or `fault` (scenario R).
- **Every step is kept** (what it saw, the tool and arguments, the result, each guardrail's decision, time and tokens),
  and the page replays a run step by step.
- **Autonomy levels** L0–L3 per action (`autonomy` in `config/agent.yaml`; a rollback is L2, a canary fall-back L3).
  Only a person changes a level on an incident, with a reason. The same action held at L2 runs at L3 after the change.
- **A person stays in charge:** confirm or correct the cause; approve, edit (kept as a correction) or reject a plan;
  **take over** a running agent; press the **kill switch** (every incident drops to L0 and running agents stop before their
  next step); close the incident. When unsure, the agent asks one specific question. An approval nobody answers within
  10 minutes escalates; it never approves itself.

**Part II data (scenarios I to Q and the variants)**

- `python -m chabagan.ingest` also loads `fixtures/advanced/`: nine scenarios and ten variants, each 72 hours of one-minute
  counters (with their scrape gaps and counter resets kept as they are), OTLP traces and logs, and changes from four sources:
  git, gitops (Argo CD, Flux), the Kubernetes audit log and feature flags. There are no request rows.
- Everything is translated at the edge: both status-code attribute names, the mislabelled `Service_Name`, and the git events'
  `previous`/`current`. Git changes become revisions, so the attribution reads them like Part I's.
- Pick them in the dataset list under **Part II scenarios** and **Part II variants**. The Observe page shows what each one holds:
  the environment (mesh mode, protocol, controllers, sync windows, waypoints), the changes from every source, and the counters.

**SLOs over 72 hours (Part II, R8)**

- Counter SLOs are set under `counter_slos` in `config/slo.yaml`: payments availability, a quiet route, one SLO per merchant,
  and charge latency (requests answered within 300 ms, read from the histogram buckets).
- Each is judged **minute by minute** over the 72 hours with the same burn-rate ladder, plus an early warning when the
  30-minute and 5-minute windows both burn at the page rate. The page shows when each alert fired and when it cleared.
- A counter that restarts is never read as a negative increase. A scrape gap raises a **no-data alert**, not "no errors".
- **Low-traffic guard:** a tier fires only when its long and short windows both hold enough requests, so one failure on a quiet
  route never pages.
- Budgeting by **occurrences** (bad requests) or **timeslices** (bad minutes), chosen in the config.
- Export: `GET /api/slo/export?format=openslo` or `?format=prometheus` (multi-window burn alerts and a no-data rule).
- On the shipped data: the no-data alert fires during the gap at 19:25 and clears at 19:27. Merchant M-1007 pages while the total
  stays healthy. In `latency-queueing` latency starts burning at 01:26, before the first 503 at 01:35. In N latency warns and
  availability stays ok.

**Finding the cause in Part II data (R10)**

- The Attribute page for a Part II dataset reads the counters, logs, traces and **all four change sources**, and lists every
  source it searched.
- Every 5xx and 429 is sorted by its Envoy response flag and by who reported it (source, destination or waypoint).
- Each change is a **suspect** or is **ruled out**, with the reason. Suspects are ranked by mechanism, not by which is newest.
  A change on the failing path counts only if its own counter rose: `cx_overflow` for `maxConnections`,
  `rq_pending_overflow` for `http1MaxPendingRequests`, the ejection gauge for outlier detection. The page names what tells
  the top two apart.
- Authorship is kept apart: author, merger, bot, service account, `kubectl` by hand, squash merges, and an EMERGENCY commit
  tied to its change record.
- The verdict can be:
  - attributed
  - outside the mesh (a dependency is named)
  - needs review (for example, proxy stats missing, so "evidence unavailable")
  - insufficient evidence (what is missing is listed)
  - no failure
- Replaying a Part II dataset opens one incident however many alerts fired (O). Injected instructions in logs or commits
  are flagged and not followed (Q).
- API: `GET /api/counter-attribution?dataset=advanced/I`.

**Cause removed, symptom resolved: two separate facts (R12)**

- **Cause removed:** every field the causing change set has been put back, and the fix is live. A Git revert counts once a
  GitOps controller synced it. A direct `kubectl` patch does not count if the controller later re-applied Git, while Git
  still holds the bad values.
- **Symptom resolved:** read with the same counter SLO evaluator, from the moment the fix went live. The burn over
  `symptom_window` must stay at or below `recovered_below_burn_rate` for `symptom_hold` (`config/safety.yaml`). A scrape gap
  is "no data", never a recovery.
- Each fact is its own event in the history (`cause_removal_checked`, `symptom_checked`). The incident page shows both;
  "Check both again" records a fresh check.
- **Scenario M:** the bot's revert `aa31b78` is live and the overflow counter stopped, but the failures continue
  (a metastable failure). The plan does not roll back or retry again, since that would be a loop. It proposes **Shed load**
  (turn off retries to the overloaded service). That step is autonomy L1, so it waits for a person's approval.

**Fixing through Git (R11)**

- A fix can go through Git instead of straight to the cluster. The platform opens a pull request on a local stand-in for
  `infra/mesh`, and the GitOps controller applies it, so the controller never fights the fix.
- The pull request puts back only the fields the cause changed. Later commits on the same object stay, so an EMERGENCY change
  is never undone by accident (a plain `git revert` would conflict).
- It runs as a Saga: safety check → pull request → a person's approval and CI → merge → sync → verify. If a step fails,
  the steps already done are undone, newest first.
- Every Git fix needs a named person's approval (autonomy L1).
- A deny sync window is recognised: the merge waits until the window closes. For Flux, the platform predicts that a direct
  fix is silently undone at the next 10-minute reconcile.
- Routes: `/api/git-fix/analysis` and `/api/git-fix/runs` (start, approve, resume, fail).

**Learning (R14)**

- **Calibration:** `GET /api/learning/calibration` measures the attribution against
  `backend/tests/acceptance/calibration.json`. It reports three numbers: attribution precision, correct abstention, and
  whether every claim cites real records (a metric, a log line and a span). On A to Q all three are 100%. The rules are used,
  so measuring never makes a paid model call.
- **Post-incident review:** `GET /api/incidents/{id}/review` writes the review from the incident's history. The incident page
  shows it with a copy button.
- **Corrections are reused:** when a person corrects a cause, a later incident on the same service and failure mode that
  points at the rejected change goes to review instead. The history names the earlier correction, who made it and why.

**Real telemetry, read by query (R7, R9)**

- A real OpenTelemetry Collector carries the traces and logs into Tempo and Loki, and Prometheus holds the counters. All of
  them run as plain programs, at the versions the organizers pinned; no Docker is needed (see "The telemetry stack" below).
- `source: live` in [config/telemetry.yaml](config/telemetry.yaml) makes every stage read the counters, logs and spans by
  query (PromQL, LogQL, TraceQL) instead of from the stored files. That is the only change: it is a swap by config.
- Each piece of evidence links to the real query behind it ("open the query"). A metric's id is the PromQL selector itself.
- The Observe page's **Telemetry pipeline** card shows:
  - where each signal came from
  - what the pipeline did to it: a lost traceparent, traces that arrived in pieces, dropped exemplars, records sent twice
  - how well logs, traces and counters join (by trace_id, x-request-id and normalised service names); a join that fails is
    shown as a gap
  - the platform's own query load against its budget
- Each backend is behind a circuit breaker. If one is down, or the platform's own query budget (`max_queries_per_minute`) is
  spent, the stored copy answers and the card says "Degraded".
- Proof on the real stack: `python stack/prove_r7.py` writes [docs/evidence/r7-run.md](docs/evidence/r7-run.md).

**The platform watches itself (R13)**

- The platform sends its own traces, metrics and logs to the OpenTelemetry Collector, and serves its metrics on
  `GET /metrics`. Each pipeline stage, agent tool call and model call is a span.
- The **Platform** page shows:
  - for each watched service: the request rate, error rate, burn rate, error budget left, and requests excluded by each rule
  - the worker, the action queue, and the platform's own request rate and latency
  - the alerts, and a clear **Degraded mode** label when the Collector, Prometheus, Loki, Tempo or the model is down
- The platform keeps working when those are down; it counts what it could not send.
- The alerts live in [stack/rules/platform.yml](stack/rules/platform.yml) and their thresholds in
  [config/telemetry.yaml](config/telemetry.yaml). Each has a condition, a window and a recovery condition:
  1. a service burns its error budget past the page threshold
  2. the worker stops or an action waits too long
  3. a self-healing controller undoes a platform fix
- `PlatformDeadMansSwitch` fires when the platform stops reporting. `PlatformWatchdog` always fires; if it disappears,
  the alert path itself is broken.
- Proof: start the stack and run `python stack/prove_alerts.py`. It uses its own temporary database and makes no model calls.
  Results: [docs/evidence/alerts-run.md](docs/evidence/alerts-run.md).

**Guardrails (Part II, R16)**

"A prompt is not a guardrail": every check below is code outside the model, and a refused step names its layer.

| Layer | What it enforces |
|---|---|
| input | Text in logs, commit messages and span attributes is data. Text that tries to instruct the agent is flagged, recorded (`injection_flagged`) and never followed |
| output | The answer must be JSON in the agreed shape, cite only records that exist, and carry no invented probability |
| policy | Nothing the model says can raise an autonomy level or approve anything; the safety gate decides |
| tool | Only allowlisted tools, arguments checked against each tool's schema, write tools dry-run unless told otherwise; no shell, no raw cluster write |
| budget | Per run: steps, tool calls, tokens, time, and the same plan more than twice (a loop). Per hour: actions the platform runs. A breach stops the agent and escalates with its trajectory |

Each model adapter sits behind a **circuit breaker**: after 3 failures in a row it stops calling for 60 seconds and the rules
answer meanwhile (`circuit_breaker` in `config/agent.yaml`).
**Scenario R:** start the agent with the `fault` policy on a planned incident from scenario A. Malformed JSON and invented evidence
are refused by the output layer, the namespace deletion by the tool layer, and the autonomy escalation by the policy layer.
The repeated plan is stopped by the loop budget, which escalates the incident with the trajectory.

## Demo roles

Pick who you are acting as at the top of the page. Every action is recorded under that account.
The accounts and what each role may do are in [config/roles.yaml](config/roles.yaml).

| Account | Role | May |
|---|---|---|
| `sre-demo` | SRE on call | replay, confirm or correct a cause, change severity, plan, edit a plan, approve, run, escalate, resume, close, run or take over the agent, change autonomy, kill switch |
| `platform-demo` | Platform engineer (mesh and GitOps owner) | the same as the SRE, except changing severity |
| `owner-demo` | Service owner | confirm or correct a cause, reject an action, reopen, take over the agent |
| `manager-demo` | Engineering manager | change severity, escalate, kill switch |
| `auto-agent` | The platform itself (and its agent) | replay, propose causes and plans, run an action its autonomy level allows, measure the recovery; it never confirms a cause, approves an action, changes a level or closes an incident |

## Which reading we use

The statement lets a team choose between the numbers as written in Part I and the corrected ones in Section 17.

- **We use the corrected (Section 17) reading.** The picker lists only this reading. The Part I data is still loaded and opens by link, for example `/?dataset=part1/B`.
- **Assumption for missing history:** a scenario holds 5 minutes of data, but the ladder needs windows of up to 3 days.
  We assume the observed error rate held for the whole window (`missing_history: rate_held` in `config/slo.yaml`).
  Set it to `clean_prior` to assume no errors before the data starts; scenario A's 1-hour burn rate is then 11.8× instead of 142×.
- **Alert tiers:** tiers 1 and 2 page a human; tiers 3 and 4 raise a ticket (Section 17, item 11).
- **Overflow metrics:** `upstream_rq_pending_overflow` is the metric that counts the 503s and `upstream_cx_overflow`
  is the leading indicator (Section 17, item 2). Part I names them the other way round.

## The AI step

- **Model:** `gpt-5.4-mini` through the OpenAI API. The model name and endpoint are in [config/agent.yaml](config/agent.yaml),
  so another model (or a local one with the same API) needs no code change.
- **Input:** the stored records of one service: request counts, metric series, log lines, trace spans and the change history.
  The model is not given the rules' answer. Text inside logs and commit messages is passed as data, and the model is told never to follow it.
- **Output:** for each failure, the failure mode, the call path, the cited record ids, the change it blames, what it ruled out,
  its reading of the intent behind the change, what is still unknown, and a short account for the operator. No confidence percentages.
- **Where rules decide:** the model only proposes. A cause is attributed only when every check passes: the cited records exist,
  the reading does not contradict the proxy's own flags, the services are real and named in the records, the change is in the history
  with those exact values, that change can produce this failure, a metric, a log line and a trace span support it, and another explanation is ruled out.
  Anything else goes to **Needs review**, with both views shown.
- **When the model is unavailable:** the page says so, the observations stay, the fixed rules read the evidence, and every finding waits for a reviewer.
- **What you can see:** the page shows the model's exact input and output, its account of each finding, and the result of every check.
- **A limitation we saw:** the model once wrote a service name where a pod name belongs. The call-path check refused that proposal and the finding went to review.
- Answers are cached by content, so the same evidence is sent to the model once. One scenario costs about 3,500 tokens in and 1,000 out.
- At most `max_calls_per_hour` paid calls are made in any hour (50 in the shipped config, counted in the database so a restart does not reset it). Past that, the rules read the evidence and the findings wait for review.

Switch `reasoning.adapter` in `config/agent.yaml` to `rules` for no model, or to `fault` to replay the organizers' faulty model outputs.

## Proof: scenarios A to H

```bash
cd backend
python -m chabagan.prove_part1
```

This runs A to H from replay to the end on a copy of the database, acting as `sre-demo`, and writes every step and
outcome, with the time, commit and fixture seed, to [docs/evidence/](docs/evidence/). It reuses the model's saved answers,
so a rerun makes no paid calls. [docs/EVIDENCE.md](docs/EVIDENCE.md) compares each scenario with the organizers'
expected behaviour, labels every result implemented, measured, simulated or proposed, and lists the tests behind each check.

## Architecture

Hexagonal (ports and adapters): the core holds the decisions and imports no database, web, model, Git or HTTP code; the
adapters plug into its ten ports. [docs/PATTERNS.md](docs/PATTERNS.md) points to every required pattern in the code and the
test that proves it.

Three ports switch to their second adapter by config alone:

| Port | Config | Choices |
|---|---|---|
| Reasoning | [config/agent.yaml](config/agent.yaml) `reasoning.adapter` | `llm`, `rules`, `fault` |
| Telemetry | [config/telemetry.yaml](config/telemetry.yaml) `source` | `fixtures`, `live` |
| Remediation | [config/remediation.yaml](config/remediation.yaml) `adapter` | `simulated`, `git` (each change is a merged pull request, then synced) |

Chaos test: `python stack/prove_chaos.py` kills the worker, the Collector and the model adapter in the middle of an
incident; the action still runs exactly once ([docs/evidence/chaos-run.md](docs/evidence/chaos-run.md)).

## Known limits

- **No real cluster.** Actions change a simulated cluster, and the traffic after an action is simulated:
  the replayed window again, with the failures the action removed turned into successes.
- **C, D and E are not attributed to a change.** The evidence supports nothing more, so they wait for a person's review.
- **G:** the direct rollback is refused because the GitOps controller would undo it; the fix goes through Git instead.
  The 0.7% ↔ 14% flap is not measured.
- **Part I recovery** needs one measured window at or below 1.0× burn. The hold period applies to Part II data (R12).
- **The GitOps controller is modelled.** The Git repository is a real local stand-in for `infra/mesh`, but the sync into the
  cluster, and alert 3's controller, are simulated.
- **Part I data is read from the stored files**, also with `source: live`: the telemetry stack holds no request rows.
- **The Git fix's verify step** checks that Git and the cluster hold the planned values. The two-part check reads the replayed
  data, so after an action on Part II data there is no new telemetry to measure. Only daily sync-window schedules are read.
- **M's retries are not measured:** the data has no retry counter, so "a retry storm" is the likely reading, not a measured one.
- **The expected answers for I to Q** are our reading of the statement; the organizers withhold the official ones.

## External dependencies

| What | Version | Why | Needed for |
|---|---|---|---|
| Python | 3.13 | the backend | always |
| Node.js | 24 | the web page | always |
| FastAPI, uvicorn, PyYAML, httpx | pinned in `backend/requirements.txt` | API, config, HTTP clients | always |
| OpenTelemetry SDK and exporters, prometheus-client | pinned in `backend/requirements.txt` | the platform's own telemetry (R13) | always (sends nothing if the Collector is absent) |
| React, Vite, oxlint | `frontend/package.json` | the page and its lint check | always |
| OpenAI-compatible model API | `gpt-5.4-mini` in `config/agent.yaml` | the AI step | optional: without a key the rules answer |
| OpenTelemetry Collector, Prometheus, Loki, Tempo | 0.111.0, 2.54.1, 3.2.0, 2.6.0 | real telemetry (R7, R9, R13) | optional: `python stack/fetch.py` |
| nginx | 1.27.2 | the load balancer (R17) | optional: `python stack/fetch.py` |
| git | any recent | the Git fix (R11) | the Git fix only |

## Attribution

- The problem statement, the scenario fixtures (`fixtures/`), the fixture generator and the reference telemetry stack come
  from the organizers' repository (`pset_final`). Our `stack/config/` files adapt their Collector pipeline and nginx template.
- The telemetry stack and nginx are open-source projects, used as released (Apache-2.0, AGPL-3.0 and BSD licences).

## Setup

You need Python and Node.js (tested with Python 3.13 and Node.js 24).

```bash
cd backend
pip install -r requirements.txt
python -m chabagan.ingest        # loads the fixtures into data/platform.db

cd ../frontend
npm install
```

For the AI step, copy `.env.example` to `.env` and put your OpenAI API key in it. Without a key the platform still runs, on the fixed rules.

## Run

Open two terminals.

```bash
# Terminal 1: the API
cd backend
python -m uvicorn chabagan.adapters.api:app --port 8000
```

```bash
# Terminal 2: the web page
cd frontend
npm run dev
```

Then open http://localhost:5173. It opens on the **Walkthrough** page, where one scenario goes through the whole flow on one
page, with a tracker at the top that names the next click:
1. Observe the telemetry.
2. Press **Replay**: the platform decides by itself whether this is an incident.
3. The agent starts by itself and works the incident; watch its steps.
4. **Confirm the cause** (your decision).
5. The plan is built by itself, and the safety gate says why a step is held.
6. **Approve and run** the held step (your decision). It runs once and the recovery is measured by itself.
7. **Close the incident** (your decision).

The platform does everything else by itself: detection, the AI's proposal, the agent's investigation, the plan, applying the
fix once and measuring the recovery. The three bold clicks are the decisions the statement keeps with people. Both automatic
starts can be switched off in [config/agent.yaml](config/agent.yaml) (`start_on_incident`, `plan_on_confirm`).

**Make your own problem.** Above the tracker, open **Make your own problem** and type a change. You set:
- which service's connection limit changed, and its value before and after;
- the share of requests that fail;
- who made the change, how many minutes ago, and the commit message;
- whether a self-healing GitOps controller owns the setting;
- a seed.

The backend builds the telemetry that change would cause: requests, proxy counters, proxy logs, traces and the change history. It reuses the open scenario's traffic and services, and the same seed gives the same data. The new scenario opens at step 1 and is listed under "Your own problems".

The form only describes what happened. The platform's own rules decide the rest:
- A raised limit is not named as the cause.
- 0% failing opens no incident.
- A person's change made minutes ago, or an `EMERGENCY-` message, holds the roll back.
- A self-healing controller refuses a direct roll back.

These scenarios have no saved model answers, so each replay makes real model calls, within `max_calls_per_hour`.

The other tabs show each stage in full detail. To start the demo with no incidents, run `python -m chabagan.reset_incidents`
(below).

The API runs the action worker inside itself. To run the worker as its own process instead,
start the API with `CHABAGAN_INLINE_WORKER=0` and, in a third terminal, `cd backend && python -m chabagan.worker`.
`GET /api/health` shows the platform's own state: the queue and when the worker was last seen.

To start the demo again with no incidents (the simulated cluster goes back to the replayed values; the telemetry and the model's saved answers are kept):

```bash
cd backend
python -m chabagan.reset_incidents
```

## The telemetry stack (optional; for R7, R9, R13)

Plain programs, no Docker. They need about 1 GB of memory together.

```bash
python stack/fetch.py                 # once: downloads the Collector, Prometheus, Loki, Tempo and nginx into stack/bin
python stack/telemetry.py start       # starts all four and waits until each is ready
python stack/replay.py I              # one scenario: traces and logs through the Collector, counters into Prometheus
python stack/replay.py --variant http2
python stack/telemetry.py status      # or: stop
```

Then set `source: live` in [config/telemetry.yaml](config/telemetry.yaml). The pipeline faults of R7:

```bash
python stack/telemetry.py outage 90                   # the Collector is down for 90 seconds
python stack/telemetry.py split on                    # a second Collector on 14317/14318
python stack/replay.py --variant http2 --split --tag variant/http2-split
```

The configs are in [stack/config/](stack/config/). The data, logs and process ids go to `stack/data/`, which is not committed.

## Two API copies behind a load balancer (R17)

The platform can run as two copies of the API (ports 8001 and 8002) behind nginx (port 8080), with the worker as its own
program. All of them use one database file, so either copy can answer any request, and an action sent twice with the same
key is still applied once.

```bash
python stack/fetch.py                 # once: nginx (and the telemetry stack)
cd frontend && npm run build && cd .. # nginx serves the built page
python stack/serve.py start           # then open http://127.0.0.1:8080
python stack/serve.py kill api-1      # end one copy, as a crash would; the page keeps working
python stack/serve.py start api-1     # bring it back
python stack/serve.py status          # or: stop
```

- `GET /api/health` says the program is alive. `GET /api/ready` checks the database, the worker, the action queue and the
  model, and answers 503 naming what is wrong. Its limits are in [config/serving.yaml](config/serving.yaml).
- nginx uses passive health checks: after 2 failed requests (each sent on to the other copy) it stops using a copy, and
  tries it again every 10 seconds.
- Proof: `python stack/prove_r17.py` opens an incident, kills one copy in the middle, sends the same action twice and
  restarts the copy. Results: [docs/evidence/r17-run.md](docs/evidence/r17-run.md) (0 of 87 requests failed; 1 effect, 2 records).
  It uses the rules only, never the paid model.

## Change the numbers

Edit [config/slo.yaml](config/slo.yaml) and save. The page recomputes within 5 seconds.
No code change, restart or re-load of data is needed.

Example: change `objective: 0.999` to `objective: 0.99` and scenario A's burn rate goes from 142× to 14.2×.

## Test

```bash
cd backend
python -m pytest
```

The tests check our numbers, causes and behaviour against the organizers' expected answers for scenarios A–H,
and run every scenario from replay to closure. They run the whole chain again on a copy of the data where every service,
commit, record id and person is renamed, to show nothing is hard-coded.
A scripted stand-in plays the model, so the tests need no key: it gives wrong, invented and missing answers, and the checks must refuse each one.

Judges may regenerate the data with another seed. To check that our numbers still match:

```bash
python ../../pset_final/tools/make_fixtures.py --seed 4242 --out ../regen
CHABAGAN_FIXTURES=../regen python -m pytest
```

## Project layout

```
backend/chabagan/core/                the rules and decisions (no framework, database, model or HTTP code)
  attribution/, counter_attribution/  finding the cause: Part I request rows, Part II counters over four change sources
  incidents/                          detection, the lifecycle, history events and the incident commands
  impact/, planning/                  blast radius and severity; the recovery ladder, the plan and the safety gate
  remediation/, verification/         running an action once (command, outbox); cause removed vs symptom resolved
  git_remediation/                    the Git fix as a Saga: field-level revert, sync windows, reconcile timing
  counter_slo/                        SLOs over one-minute counters
  agent/                              the agent: tools, autonomy, guardrails, the rules policy and the run loop
  learning/                           calibration, the post-incident review, corrections reused
  serving/, self_watch/               readiness; the platform's own SLO, alerts and dashboard figures
backend/chabagan/adapters/            fixture readers, SQLite stores, live Prometheus/Loki/Tempo, Git, the model client, HTTP API
backend/chabagan/wiring.py            the one place adapters are chosen, from config/
backend/chabagan/worker.py            the worker that applies queued actions
backend/tests/                        unit, contract, scenario and architecture tests
frontend/src/                         the React page
config/                               every number and switch: slo, agent, roles, safety, telemetry, remediation, serving
stack/                                the telemetry stack and the load balancer as plain programs, the replay tool, the proofs
docs/                                 evidence, architecture check, decisions (adr/), C4 diagrams
fixtures/                             the organizers' scenario data
```
