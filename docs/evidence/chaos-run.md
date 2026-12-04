# Chaos: worker, Collector and model adapter down in the middle of an incident

Run 2026-12-05T03:21:54+06:00, commit `5c90ae0`. Raw data: [chaos-run.json](chaos-run.json). Label: **measured**.

Incident INC-001 (corrected/A), action INC-001-P1-A2 (roll_back), approved before the chaos.

At 2026-12-05T03:21:55+06:00 the worker was killed, the Collector stopped for 60 s, and the model adapter pointed at a dead address.

| Check | Expected | Observed |
|---|---|---|
| First send while down | queued, not run | incident EXECUTING, replay: False |
| Second send, same key | a replay | incident EXECUTING, replay: True |
| Applied while the worker was down | 0 | 0 |
| Attribute stage while the model is down | answers; the failure is shown and the rules read the evidence | HTTP 200; no API key is set: put LLM_API_KEY in the .env file |
| Readiness while the worker is down | not ready, naming the worker | not_ready after 12.6 s: worker: last heartbeat 16s ago, over the 15s limit; queued actions are not being applied (expected to run as its own process) |
| Incident page while down | 200 | 200 |
| After everything is back: effects of the key | 1 | 1 |
| action_executed / action_replayed records | 1 / 1 | 1 / 1 |
| Incident status after the worker applied and verified it | VERIFYING | VERIFYING |
| Paid model calls | 0 | 0 |

Nothing was lost: the request waited in the outbox (saved with the status change in one transaction) until a worker came back. Nothing ran twice: the second request with the same key was recorded as a replay.
