# R7 and R9 on the real stack

Run 2026-12-05T03:08:57+06:00, commit `4cc1ad8`, Windows 11, no Docker. Raw data: [r7-run.json](r7-run.json). Label: **measured**.

## Same answer by query as from the stored files

19 of 19 Part II datasets give the same attribution read live (Prometheus, Loki, Tempo) as read from the stored files.

| Dataset | Live | Stored | Same | Read from |
|---|---|---|---|---|
| advanced/I | attributed d41c9e0 | attributed d41c9e0 | yes | counters live, logs live, traces live |
| advanced/J | no_failure | no_failure | yes | counters live, logs live, traces stored |
| advanced/K | attributed FLAG-5 | attributed FLAG-5 | yes | counters live, logs live, traces live |
| advanced/L | dependency | dependency | yes | counters live, logs live, traces live |
| advanced/M | attributed aa31b77 | attributed aa31b77 | yes | counters live, logs live, traces live |
| advanced/N | insufficient_evidence | insufficient_evidence | yes | counters live, logs live, traces stored |
| advanced/O | attributed c9e10a2 | attributed c9e10a2 | yes | counters live, logs live, traces live |
| advanced/P | insufficient_evidence | insufficient_evidence | yes | counters live, logs live, traces live |
| advanced/Q | attributed e7c0a11 | attributed e7c0a11 | yes | counters live, logs live, traces live |
| variant/ambient-waypoint | attributed 3c9a0de | attributed 3c9a0de | yes | counters live, logs live, traces live |
| variant/authorship-ambiguity | attributed AUDIT-8 | attributed AUDIT-8 | yes | counters live, logs live, traces live |
| variant/gitops-flux-slow | attributed a41f9c2 | attributed a41f9c2 | yes | counters live, logs live, traces live |
| variant/gitops-revert-conflict | attributed f3e8d21 | attributed f3e8d21 | yes | counters live, logs live, traces live |
| variant/gitops-sync-window | attributed a41f9c2 | attributed a41f9c2 | yes | counters live, logs live, traces live |
| variant/http2 | attributed 7f0d2c4 | attributed 7f0d2c4 | yes | counters live, logs live, traces live |
| variant/latency-queueing | attributed a41f9c2 | attributed a41f9c2 | yes | counters live, logs live, traces live |
| variant/outlier-full | attributed 8d1e5b3 | attributed 8d1e5b3 | yes | counters live, logs live, traces live |
| variant/outlier-partial | needs_review | needs_review | yes | counters live, logs live, traces stored |
| variant/stats-missing | needs_review | needs_review | yes | counters live, logs live, traces live |

## Injected faults noticed (scenario I)

- **trace propagation**: fault. 1 CLIENT span(s) arrived with no parent: the traceparent header was lost between services. They are still used as evidence of calls that left the caller.
- **trace completeness**: ok. Every span's parent is in the same trace: no trace arrived in pieces.
- **tail sampling**: fault. 2 Collectors judged traces in the last 15 minutes with no trace-id routing in front of them: each judges only part of a trace, so a part with no error span can be dropped and an error trace can arrive with spans missing.
- **exemplars**: gap. Prometheus runs without exemplar storage, so exemplars are dropped: a metric point cannot be joined to its trace. Metrics and traces are joined by service and time instead.
- **double counting**: ok. No record was returned twice.
- **log to trace (trace_id)**: ok. All 4 log lines with a trace_id join to a stored trace.
- **x-request-id**: gap. No x-request-id in the logs: this join is not possible on this data.
- **service names**: ok. 2 service(s) join across counters and spans after normalising labels (ledger-service, payments-api). Only in spans: kyc-service.

## Split tail sampler

- While the spans went to two Collectors: **fault**. 2 Collectors judged traces in the last 15 minutes with no trace-id routing in front of them: each judges only part of a trace, so a part with no error span can be dropped and an error trace can arrive with spans missing. (127.0.0.1:18888, 127.0.0.1:8888)
- Spans of error traces: sent 12; kept with one Collector 12; kept with the split 12.

## Collector down for 90 seconds during a replay

- Down from 2026-12-05T03:11:51+06:00 to 2026-12-05T03:13:25+06:00. The platform labelled itself degraded: yes; it answered every status call during the outage (22 calls).
- Log lines: sent 4, stored 4.
- Error spans (the tail sampler keeps all of them): sent 8, stored 8, missing 0.
- Records returned twice and counted once: 0.
- The sender: http://127.0.0.1:4318/v1/traces: Collector unreachable; holding the batch and retrying / variant/http2-outage-1796418707: sent 44 spans and 4 log records (1 batches waited for the Collector)

## Limits

- The counters are backfilled into Prometheus with promtool; they do not pass through the Collector (it carries live data only).
- Only the Part II datasets are read live. Part I (A to H) has request rows, which the stack does not hold; it is read from the stored files.
- The tail sampler keeps every error trace and 10% of the rest, so fewer spans are read live than are stored.
- The split is noticed from the Collectors' own metrics. Whether spans are actually lost depends on the trace ids (the 10% sampler decides by trace id); the run above shows how many error-trace spans were kept.
