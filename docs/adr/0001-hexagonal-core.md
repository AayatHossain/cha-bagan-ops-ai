# 0001. A core with no outside code, behind ten ports

**Status:** Accepted, 2026-12-03.

## Context

The statement asks for hexagonal architecture and names ten ports. Judges may swap the data (another seed, renamed
identifiers) and expect a port to switch adapters by configuration. The same incident logic has to run on stored fixtures
and on live Prometheus, Loki and Tempo, with a model or with fixed rules, against a simulated cluster or through Git.

## Decision

- `backend/chabagan/core/` holds every calculation, rule and decision. It imports nothing that talks to the outside: no
  database, web framework, HTTP client, model SDK or Git.
- The core states what it needs as ten ports in `core/ports.py`: MetricsQuery, LogQuery, TraceQuery, ChangeEvent,
  Remediation, Reasoning, Notification, AuditStore, Clock and IncidentCommand.
- Adapters in `adapters/` implement the ports. They are put together in one place, `wiring.py`, from the files in `config/`.
- Everything that comes from outside is translated at the edge (Anti-Corruption Layer), so the core sees one shape of
  record whatever the source.

## Consequences

- `tests/test_architecture.py` fails the build if a core module imports an adapter or an outside library.
- Contract tests (`tests/test_port_contracts.py`) run the same checks against every adapter of a port. Telemetry
  (fixtures/live), reasoning (llm/rules/fault) and remediation (simulated/git) each switch by config alone.
- The cost is more small files, and data passed through plain records rather than library objects.

## Alternatives considered

- **Calling SQLite, httpx and the model directly from the stages.** Faster to write, but a swap would mean editing the
  stages, and "no stage depends on a vendor" could not be shown by a test.
