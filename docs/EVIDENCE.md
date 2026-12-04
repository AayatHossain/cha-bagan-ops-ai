# Rules of evidence

This page lists what the platform does for Part I and how each claim can be checked again.
Raw results live next to it in [evidence/](evidence/).

## Labels

| Label | Meaning |
|---|---|
| **implemented** | Built and covered by automated tests that run on the stored fixtures |
| **measured** | A number the platform computed from replayed telemetry in a recorded run |
| **simulated** | Behaviour of a stand-in, not a real system: the cluster that actions change, and the traffic after an action |
| **proposed** | Designed, not built yet |

## Environment

| | |
|---|---|
| Machine | Windows 11 Pro, one laptop, no container |
| Backend | Python 3.13, FastAPI, SQLite (Python's built-in `sqlite3`), PyYAML, httpx; exact versions in `backend/requirements.txt` |
| Frontend | Node 24, React 19, Vite 8 (`frontend/package.json`) |
| AI | OpenAI `gpt-5.4-mini` through the Chat Completions API, strict JSON schema output. Answers are cached in SQLite; at most 20 paid calls per hour |
| Cluster | **None.** Actions change a simulated cluster kept in SQLite (`adapters/simulated_cluster.py`) |

## Workload

- The organizers' corrected fixtures (Section 17 reading), scenarios A to H, seed **20261203**: 30,000 requests per scenario,
  100 requests per second over a 5-minute window, with metrics, logs, spans and change history.
- The same scenarios regenerated with seed **4242** (`python pset_final/tools/make_fixtures.py --seed 4242`).
- A **renamed** copy of the corrected fixtures (`backend/tests/renamed_fixtures.py`): every service name, commit, record id,
  person's e-mail domain and repository path changed.

## How to repeat it

```bash
cd backend
python -m pytest -q                       # every test, shipped fixtures
python -m chabagan.prove_part1            # A to H from replay to the end; writes docs/evidence/part1-run.*
CHABAGAN_FIXTURES=<folder made with --seed 4242> python -m pytest -q tests/test_part1_scenarios.py
```

## Raw results

| File | What it holds |
|---|---|
| [evidence/part1-run.md](evidence/part1-run.md), [part1-run.json](evidence/part1-run.json) | A to H run end to end: time, commit, seed, reasoner, paid model calls (0), every step and outcome |
| [evidence/test-run-seed-20261203.txt](evidence/test-run-seed-20261203.txt) | The full test suite: 339 passed, with time and commit |
| [evidence/test-run-seed-4242.txt](evidence/test-run-seed-4242.txt) | The chain tests on the other seed: 123 passed |

## Scenarios A to H: expected and observed

"Expected" quotes the organizers' `tests/acceptance/cases-part1.json`. "Observed" is from the recorded run and the tests in
`backend/tests/test_part1_scenarios.py`, which pass on the shipped data, the renamed copy and seed 4242.

| | Expected | Observed | Label |
|---|---|---|---|
| **A** | Indicator at the edge with exclusions; burn from two windows; cause `DestinationRule/ledger-service` maxConnections 200 → 20, `a41f9c2`, with metric, log and trace; the older revision is not the cause | 14.2%, burn 142×, tier 1 pages. Cause as expected, plus `http1MaxPendingRequests` 1024 → 10 from the same commit; `upstream_rq_pending_overflow` cited; `7c21e0b` ruled out. Rollback held (a person changed it 10 minutes earlier), approved, applied, recovered, closed: **1.64%** of the budget used | implemented, measured; recovery **simulated** |
| **B** | User-visible indicator essentially unchanged; burn below the page threshold; spike attributed to the canary route | 0.07% user-visible, 0.7×, a ticket and no page. Cause on the canary subset, not the service. Traffic moved off the canary, recovered, closed | implemented, measured; recovery **simulated** |
| **C** | Shed requests excluded by the stated rule and counted; user-visible rate shown separately; shed rate reported | `mesh-local-rate-limit` removed 9,000 requests (30%); user-visible 0.50%. No cause named; waits for review | implemented, measured |
| **D** | `upstream_rq_retry` and `upstream_rq_total` shown; amplification and its counters; budget charged on the user-visible rate | 32,400 attempts and 2,400 retries: 11.1% of attempts failed, 3 attempts per failed request, 1.08× load. Budget charged on 4% | implemented, measured |
| **E** | No budget burn; SEV-2 with the pod named; the service not named as the cause; blast radius that replica | 0.4×, no tier fires, a ticket. SEV-2, blast radius pod `payments-api-7d9f8c6b5-x4k2p`, no cause named (no change history) | implemented, measured |
| **F** | Rollback proposed, not executed; approval required; audit shows the person, the age and the reason | Held by two checks: tanvir.ahmed changed it **22 minutes** earlier, and `EMERGENCY-1142`. The machine's attempt to run it was refused with `RECENT_HUMAN_CHANGE` and recorded. It ran only after a person approved | implemented; recovery **simulated** |
| **G** | Conflict with the self-healing controller detected; refuses and escalates; evidence of the two writers | Rollback refused by the self-heal check (Argo CD, `infra/mesh`, reverts within 30 s); escalated with both log lines and the controller's sync counters | implemented |
| **H** | No infinite retry; escalation with the full evidence bundle; status and history readable while the service is down | The failed earlier rollback is not proposed again; escalated with the evidence; nothing executed. `GET /api/health` and the history answer while every request fails | implemented |

## The extra checks of Section 13 and 14D

| Check | Where it is shown | Label |
|---|---|---|
| Exclusion rules are configurable and show which rule removed which requests | `test_acceptance_part1.py`, `test_observe_config.py`; Observe page | implemented |
| Error budget consumption survives a restart | `test_recovery.py::test_the_whole_chain_runs_from_replay_to_closure_with_the_budget_used` | implemented |
| Every cause links a metric series and a trace span | `test_part1_scenarios.py::test_every_named_cause_links_a_metric_a_log_line_and_a_span` | implemented |
| A change with no supporting evidence is unknown, not a cause | E names no cause; `test_attribution_rules.py::test_missing_evidence_downgrades_the_claim_to_correlated`, `::test_no_evidence_of_how_requests_failed_is_reported_as_unknown` | implemented |
| Rewording a fault changes the analysis | `test_attribution_rules.py::test_rephrasing_the_fault_changes_the_analysis` | implemented |
| A controlled AI failure leaves the observations and puts the record in manual review | `test_incidents.py::test_a_model_outage_leaves_the_observations_and_routes_to_manual_review` | implemented |
| Changing 99.9% to 99% recomputes everything from stored data | `test_observe_config.py::test_changing_the_objective_moves_burn_rate_budget_and_tiers` | implemented |
| A status change is tested together with the history it leaves | `test_incidents.py::test_the_state_is_rebuilt_from_the_stored_events` | implemented |
| Two submissions with one idempotency key: one effect, two records | `test_remediation.py::test_the_same_key_twice_has_one_effect_and_two_records` | implemented |
| A worker that dies mid-action: the action still runs once | `test_remediation.py::test_a_worker_that_stopped_mid_way_is_replaced_and_the_action_still_runs_once` | implemented |
| No hard-coded names, commits or ids | `test_part1_scenarios.py` on the renamed copy; seed 4242 | implemented |

## Limitations

- **The cluster and the recovery are simulated.** An action changes values in SQLite. The traffic after an action is the
  replayed window again, with the failures the action removed turned into successes. A diagram or a screenshot does not
  prove a recovery; these windows are labelled `simulated` everywhere they appear.
- **One action per cycle.** After an action the incident is verified; another action needs a new cycle through planning.
- **C, D and E are not attributed to a change.** C's 429s are excluded from the indicator. D's retry change cannot produce
  upstream errors. E has no change history. All three wait for a person's review, as the evidence supports nothing more.
- **G's flap is not measured.** The corrected reading's 0.7% ↔ 14% flap and the growing self-heal back-off are not computed.
  The platform refuses the direct change; the Git route that a self-healing controller accepts is Part II (R11).
- **Recovery needs one window at or below 1.0× burn.** There is no hold period yet; Part II (R12) adds it.
- **Ages are on the replay's clock**: the end of the replayed telemetry plus the time since the replay. Opening an incident
  later makes "10 minutes ago" grow, as it would in real time.
- Proposed, not built: everything in Part II (the agent and guardrails, 72-hour data, live telemetry, the load balancer).
