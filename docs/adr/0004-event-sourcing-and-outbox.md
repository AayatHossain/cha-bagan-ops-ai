# 0004. History as events, and actions through a transactional outbox

**Status:** Accepted, 2026-12-04.

## Context

Judges must be able to see who did what and why at every step, and the history must survive a refresh and a restart. An
approved action must run once even if the request is sent twice, an API instance dies, or the worker is killed in the
middle (R5, R17, the chaos test).

## Decision

- **Event Sourcing:** an incident is stored only as its events: detected, attributed, planned, approved, executed,
  verified, closed. `core/incidents/incident.py` rebuilds the incident from them in order. Nothing is edited or removed. A
  write states how many events it read (optimistic concurrency), so two writers cannot both succeed on stale state. The
  pages are read views of the events (CQRS).
- **Transactional Outbox:** a request to act is saved in the same SQLite transaction as the status change that allows it
  (`adapters/sqlite_audit.py`). A separate worker claims each entry and applies it.
- **Idempotency:** every action carries a key. The same key again gives one effect and two records (`action_executed`,
  `action_replayed`), and the first result is returned.

## Consequences

- The history is the audit trail, so it cannot disagree with the incident.
- An action is never lost (it waits in the outbox) and never applied twice. This is shown on real processes in
  `docs/evidence/chaos-run.md` and `docs/evidence/r17-run.md`.
- Reading an incident means replaying its events. That is cheap at this size; a snapshot would be needed at a much larger
  scale.

## Alternatives considered

- **A mutable incidents table with an audit log beside it.** The two can drift apart.
- **Calling the cluster inside the API request.** A crash between the call and the write loses the record, or repeats the
  call.
