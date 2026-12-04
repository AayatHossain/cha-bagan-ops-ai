# 0006. The telemetry stack runs as plain programs, not in Docker

**Status:** Accepted, 2026-12-05.

## Context

R7, R9 and R13 need a real OpenTelemetry Collector with one backend per signal. The organizers give a Docker Compose stack
and call it "a reference, not a requirement: any backend per port is acceptable". The demo laptop has no Docker or WSL and
about 16 GB of memory; the organizers say their stack needs 6–8 GB free on top of the platform. Judges watch the demo on the
team's machine.

## Decision

- Run the same programs at the same pinned versions as plain processes:
  - OpenTelemetry Collector contrib 0.111.0
  - Prometheus 2.54.1
  - Loki 3.2.0
  - Tempo 2.6.0
  - nginx 1.27.2 for R17
- `stack/fetch.py` downloads them and checks each against its project's checksum file (nginx publishes none, and the script
  says so).
- `stack/telemetry.py` starts, stops and checks them, and injects the Collector faults (outage, a second Collector).
  `stack/serve.py` runs the two API copies, the worker and nginx.
- The configs keep the organizers' pipeline (memory_limiter, resource, transform, tail_sampling, batch), with local
  addresses.

## Consequences

- The stack starts in seconds and uses about 1 GB.
- A few native settings differ from the Docker defaults, so that replayed (old-dated) data can be searched: Loki saves idle
  streams after a minute, Tempo searches by arrival time, and the replay tool asks both to flush. Each is commented in
  `stack/config/`.
- The organizers' fault scripts (`docker stop`) have native equivalents in `stack/telemetry.py`.
- `stack/fetch.py` downloads Windows builds; other systems can use the organizers' Docker stack or their own installs.

## Alternatives considered

- **Docker Desktop with WSL 2.** It needs an install, a reboot and 6–8 GB of free memory on a 16 GB laptop, for no gain
  in what the judges can see.
