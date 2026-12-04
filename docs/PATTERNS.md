# Architecture check: every required pattern, where it is, and what proves it

Statement Section 19 names the style and the patterns. This page points to each one in the code and to the test or run
that shows it works. Paths are under `backend/chabagan/` unless they start with `stack/` or `config/`.

## Style: Ports and Adapters (hexagonal)

The core (`core/`) holds the rules and decisions and imports no database, web, model, Git or HTTP code. Everything outside
comes in through a port in `core/ports.py`, and the adapters in `adapters/` are put together in one place, `wiring.py`.

| Port | Adapters | Chosen by |
|---|---|---|
| `MetricsQuery` | `adapters/sqlite_store.py` (stored fixtures), `adapters/live_telemetry.py` (Prometheus) | `config/telemetry.yaml` `source` |
| `LogQuery` | `adapters/sqlite_evidence.py`, `adapters/live_telemetry.py` (Loki) | `config/telemetry.yaml` `source` |
| `TraceQuery` | `adapters/sqlite_evidence.py`, `adapters/live_telemetry.py` (Tempo) | `config/telemetry.yaml` `source` |
| `ChangeEvent` | `adapters/sqlite_evidence.py` (git, gitops, k8s audit, feature flags) | - |
| `Remediation` | `adapters/simulated_cluster.py`, `adapters/gitops_cluster.py` (pull request, merge, sync) | `config/remediation.yaml` `adapter` |
| `Reasoning` | `core/attribution/rule_reasoner.py`, `adapters/openai_reasoner.py`, `adapters/fault_reasoner.py` | `config/agent.yaml` `reasoning.adapter` |
| `Notification` | `adapters/sqlite_notifier.py` | - |
| `AuditStore` | `adapters/sqlite_audit.py` | - |
| `Clock` | `adapters/system_clock.py` (tests: `FixedClock`) | - |
| `IncidentCommand` | `core/incidents/service.py`, served over HTTP by `adapters/api.py` | - |

Proof:
- `tests/test_architecture.py` fails the build if any core module imports an adapter or an outside library.
- `tests/test_port_contracts.py` runs the same checks against every adapter of each port.
- `tests/test_live_swap.py` runs the same incident with each remediation adapter, and checks the adapters are chosen by
  config alone.
- The telemetry swap on the real stack is in [evidence/r7-run.md](evidence/r7-run.md): 19 of 19 datasets give the same
  answer.

## The patterns

| Pattern | Where | Proof |
|---|---|---|
| **Strategy + Specification** | Exclusion rules (`core/exclusions.py`): each rule says what it removed ("rollout = canary"). Budgeting method: occurrences or timeslices (`core/counter_slo/config.py`). Ladder policy (`core/planning/ladder.py`, `plan_builder.py`). Autonomy level per step (`core/agent/autonomy.py`) | `test_excluded_traffic.py`, `test_observe_config.py`, `test_counter_slo.py`, `test_planning.py`, `test_agent.py` |
| **State** | The ten statuses and the only moves allowed between them (`core/incidents/lifecycle.py`, `ALLOWED_MOVES`); a wrong move raises `TransitionNotAllowed` | `test_incidents.py`, `test_cause_review.py`, `test_planning.py` |
| **Event Sourcing + CQRS** | Nothing about an incident is stored except its events; `core/incidents/incident.py` `rebuild()` reads them in order. Agent runs are a trajectory of steps (`core/agent/trajectory.py`). The pages are read views (`adapters/incident_json.py`) | `test_incidents.py::test_the_state_is_rebuilt_from_the_stored_events`, the trajectory replay in `test_agent.py` |
| **Observer / Domain Events** | `IncidentService.commit` hands every new event to its listeners (`wiring.py`: the notifier, which turns events into pages, tickets and approval requests). No stage calls the notifier or the page; the page reads views of the stored events | `test_incidents.py`, `test_port_contracts.py::test_the_notifier_keeps_what_it_was_told` |
| **Pipes and Filters** | Replay → observe → attribute → decide → plan → gate → execute → verify, each with typed input and output (`core/observe.py`, `core/attribution/attribute.py`, `core/incidents/detection.py`, `core/planning/plan_builder.py`, `core/planning/guards.py`, `core/remediation/`, `core/verification/`). Any stage can end the chain with a recorded reason (no incident, cause declined, action refused, escalated) | `test_part1_scenarios.py` runs A to H end to end |
| **Chain of Responsibility** | The safety gate: `GUARDS` in `core/planning/guards.py`, in the order §19 gives (human change, emergency, self-heal, sync window, idempotency, blast radius, autonomy, approval). Each refusal names its guard | `test_guards.py` (one test per guard, plus the order) |
| **Command + Saga** | An action is a command with an idempotency key, a precondition, an execute step and an undo step (`core/remediation/commands.py`). The Git fix is a Saga whose steps are undone in reverse on failure (`core/git_remediation/saga.py`) | `test_remediation.py`, `test_git_remediation.py` |
| **Transactional Outbox** | A request to act is saved with the status change in one transaction (`adapters/sqlite_audit.py` `append(events, …, outbox)`); a separate worker applies it (`worker.py`) | `test_remediation.py` (one effect, two records; a worker that died mid-way), [evidence/chaos-run.md](evidence/chaos-run.md) |
| **Anti-Corruption Layer** | Fixture formats (`adapters/fixtures.py`, `adapters/advanced_fixtures.py`), the backends' answers (`adapters/live_telemetry.py`: base64 ids, enum names, Loki streams), raw model text (`adapters/reasoning_prompt.py`), and at pipeline level the Collector's `transform` processor (`stack/config/otel-collector.yaml`) | `test_advanced_fixtures.py`, `test_live_telemetry.py`, `test_reasoning_adapters.py` |
| **Circuit Breaker, Bulkhead, Retry Budget** | A breaker on the model adapter and on the agent's model policy (`adapters/circuit_breaker.py`), and one per backend (`adapters/live_telemetry.py`), each falling back on its own. Bulkhead: every outbound adapter has its own breaker, and the self-telemetry exporters have bounded queues. Retry and load budgets: the platform's own query budget (`live.max_queries_per_minute`), the agent's step, tool-call, token and time budgets | `test_guardrails.py`, `test_live_telemetry.py`, `test_self_telemetry.py` |

## The chaos test

The worker, the Collector and the model adapter were all taken down in the middle of an incident while the same action was
sent twice. The action ran once, after the worker came back, and the second request stayed a replay. The page and the
history answered throughout. See [evidence/chaos-run.md](evidence/chaos-run.md) (`python stack/prove_chaos.py`).
