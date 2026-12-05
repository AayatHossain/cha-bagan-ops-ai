"""Make a problem from a form: a judge types a configuration change and the platform builds its telemetry.

The change is always a connection-pool limit on one upstream's DestinationRule.
The generator starts from a stored scenario (its traffic, its services, its
edge metric labels), so nothing here names a service. It then writes what the
mesh would report after the change: failed requests, the proxy counters, the
proxy's log lines, the traces and the change history. The same seed gives the
same telemetry.

The generator does not decide anything. Whether a limit that was raised can
cause failures, whether the change is too recent to revert, or whether a
self-healing controller owns the object is left to the platform's own rules.
"""
import random
import re
from dataclasses import dataclass, replace
from datetime import timedelta

from chabagan.core.model import (
    ConfigRevision,
    Dataset,
    DatasetContents,
    LogLine,
    MetricSeries,
    RequestObservation,
    ServiceEntry,
    SyncController,
    TraceSpan,
)

CUSTOM = "custom"  # the reading of every dataset made from the form
POOL_FIELD = "trafficPolicy.connectionPool.tcp.maxConnections"
CHANGE_REPOSITORY = "infra/mesh"
OLDER_CHANGE_DAYS = 6  # the baseline revision that set the old value
FAILED_LATENCY_MS = 4  # a request the caller's own proxy rejects fails fast


@dataclass(frozen=True)
class CustomProblem:
    base_dataset: str  # the stored scenario whose traffic and services are reused
    upstream: str  # the service whose connection-pool limit changed
    old_value: int
    new_value: int
    failing_percent: float  # share of the caller's requests that fail after the change
    author: str
    message: str
    minutes_ago: int  # how long before the end of the telemetry the change was made
    self_heal: bool  # a GitOps controller owns the object and reverts out-of-band changes
    seed: int


class InvalidProblem(ValueError):
    """The form cannot be turned into telemetry; the message says which field to fix."""


@dataclass(frozen=True)
class BaseScenario:
    """What a made-up problem reuses from a stored scenario."""

    dataset: Dataset
    caller: str  # the service whose requests the scenario records
    requests: list[RequestObservation]
    services: list[ServiceEntry]
    edge_labels: dict[str, str]  # the labels of the caller's request counter


def upstream_choices(base: BaseScenario) -> list[str]:
    """Services the caller can call: every service in the directory except the caller and the edge entry."""
    entry = base.edge_labels.get("source")
    return [service.id for service in base.services if service.id not in (base.caller, entry)]


def build_custom_scenario(problem: CustomProblem, base: BaseScenario, scenario_id: str) -> DatasetContents:
    """Everything the platform stores for one made-up problem."""
    _check(problem, base)
    rng = random.Random(f"{problem.seed}-{problem.upstream}-{problem.new_value}")
    dataset = replace(
        base.dataset,
        id=f"{CUSTOM}/{scenario_id}",
        scenario=scenario_id,
        reading=CUSTOM,
        title=f"Your problem: {problem.upstream} maxConnections {problem.old_value} → {problem.new_value}",
    )
    changed_at = dataset.window_end - timedelta(minutes=problem.minutes_ago)
    requests = _requests(base, dataset, changed_at, problem.failing_percent, rng)
    failures = sum(1 for request in requests if request.failed)
    cluster = f"outbound|8080||{problem.upstream}.svc.cluster.local"
    return DatasetContents(
        dataset=dataset,
        requests=requests,
        metric_series=_metrics(dataset, base, problem, cluster, len(requests), failures),
        services=base.services,
        log_lines=_logs(dataset, base.caller, problem.upstream, cluster, failures),
        trace_spans=_spans(base, problem.upstream, cluster, failures),
        config_revisions=_revisions(dataset, problem, changed_at, rng),
        controllers=_controllers(problem),
    )


def _check(problem: CustomProblem, base: BaseScenario) -> None:
    if problem.upstream not in upstream_choices(base):
        raise InvalidProblem(f"upstream must be one of {', '.join(upstream_choices(base))}, not {problem.upstream!r}")
    if problem.old_value < 1 or problem.new_value < 1:
        raise InvalidProblem("old_value and new_value must be 1 or more")
    if not 0 <= problem.failing_percent <= 100:
        raise InvalidProblem("failing_percent must be between 0 and 100")
    if problem.minutes_ago < 0:
        raise InvalidProblem("minutes_ago cannot be negative")
    if not problem.author.strip() or not problem.message.strip():
        raise InvalidProblem("author and message are both needed: every commit has them")


def _requests(base: BaseScenario, dataset: Dataset, changed_at, failing_percent: float, rng: random.Random) -> list[RequestObservation]:
    """The scenario's traffic made healthy again, then the chosen share failing from the moment of the change."""
    healthy = [replace(request, outcome="success", attempt_number=1, is_canary=False, mesh_rejected=False)
               for request in base.requests]
    after = [index for index, request in enumerate(healthy) if request.timestamp >= changed_at]
    failing = set(rng.sample(after, round(len(after) * failing_percent / 100)))
    return [replace(request, outcome="error", latency_ms=FAILED_LATENCY_MS) if index in failing else request
            for index, request in enumerate(healthy)]


def _metrics(dataset, base, problem, cluster: str, total: int, failures: int) -> list[MetricSeries]:
    proxy = {"cluster": cluster, "reporter": "source", "workload": base.caller}
    values = [
        ("http_requests_total", base.edge_labels, total),
        ("http_requests_errors_total", base.edge_labels, failures),
        ("envoy_cluster_upstream_rq_pending_overflow", proxy, failures),
        ("envoy_cluster_upstream_cx_overflow", proxy, round(failures * 1.1)),
        ("envoy_cluster_upstream_cx_active", {"cluster": cluster, "workload": base.caller}, min(problem.new_value, problem.old_value)),
        ("istio_requests_total", {"reporter": "source", "source_workload": base.caller, "destination_service": problem.upstream,
                                  "response_code": "503", "response_flags": "UO"}, failures),
    ]
    return [MetricSeries(id=f"MET-{dataset.scenario}{number}", name=name, labels=labels,
                         window_start=dataset.window_start, window_end=dataset.window_end, value=value)
            for number, (name, labels, value) in enumerate(values, start=1)]


def _logs(dataset: Dataset, caller: str, upstream: str, cluster: str, failures: int) -> list[LogLine]:
    """Two of the caller's proxy rejections (when there are failures), and the upstream serving normally."""
    at = dataset.window_end - timedelta(seconds=30)
    rejection = ('{"lib":"envoy-proxy","msg":"upstream connect error or disconnect/reset before headers. '
                 f'reset reason: overflow","upstream":"{upstream}","code":503}}')
    lines = [LogLine(id=f"LOG-{dataset.scenario}{n}", timestamp=at + timedelta(seconds=n), service=caller, level="warn",
                     message=rejection, trace_id=f"tr-{dataset.scenario.lower()}0{n}", response_flags="UO", upstream_cluster=cluster)
             for n in (1, 2)] if failures else []
    served = LogLine(id=f"LOG-{dataset.scenario}3", timestamp=at + timedelta(seconds=3), service=upstream, level="info",
                     message='{"msg":"request served","status":200,"p99_ms":41}', trace_id=f"tr-{dataset.scenario.lower()}03")
    return [*lines, served]


def _spans(base: BaseScenario, upstream: str, cluster: str, failures: int) -> list[TraceSpan]:
    """A failed call rejected in the caller's own proxy, and a healthy call that reached the upstream."""
    scenario = base.dataset.scenario.lower()
    route = base.requests[0].route if base.requests else "/"
    entry = base.edge_labels.get("source") or base.caller
    failed_trace = f"tr-{scenario}01"
    healthy_trace = f"tr-{scenario}03"

    def span(number, trace, parent, service, kind, status, attributes):
        return TraceSpan(id=f"SPN-{scenario.upper()}{number}", trace_id=trace, span_id=f"{scenario}{number}",
                         parent_span_id=parent, service=service, span_kind=kind, status_code=status, attributes=attributes)

    failed = [
        span(1, failed_trace, None, entry, "SERVER", "ERROR", {"http.route": route, "http.response.status_code": 503}),
        span(2, failed_trace, f"{scenario}1", base.caller, "SERVER", "ERROR", {"http.route": route, "http.response.status_code": 503}),
        span(3, failed_trace, f"{scenario}2", base.caller, "CLIENT", "ERROR",
             {"http.response.status_code": 503, "server.address": upstream, "upstream_cluster": cluster, "response_flags": "UO"}),
    ] if failures else []
    healthy = [
        span(4, healthy_trace, None, base.caller, "CLIENT", "OK", {"http.response.status_code": 200, "server.address": upstream}),
        span(5, healthy_trace, f"{scenario}4", upstream, "SERVER", "OK", {"http.response.status_code": 200}),
    ]
    return [*failed, *healthy]


def _revisions(dataset: Dataset, problem: CustomProblem, changed_at, rng: random.Random) -> list[ConfigRevision]:
    """The older revision that set the old value, and the judge's change."""
    def revision(number, previous, current, author, at, message):
        return ConfigRevision(
            id=f"CFG-{dataset.scenario}{number}", repository=CHANGE_REPOSITORY, path=f"destinationrules/{problem.upstream}.yaml",
            object_kind="DestinationRule", object_name=problem.upstream, field=POOL_FIELD, previous_value=str(previous),
            current_value=str(current), commit_sha=f"{rng.getrandbits(28):07x}", author=author, committed_at=at,
            message=message, is_emergency=False)

    baseline_author = _baseline_author(problem.author)
    return [
        revision(1, problem.old_value // 2 or 1, problem.old_value, baseline_author,
                 changed_at - timedelta(days=OLDER_CHANGE_DAYS), f"set {problem.upstream} pool for expected volume"),
        revision(2, problem.old_value, problem.new_value, problem.author.strip(), changed_at, problem.message.strip()),
    ]


def _baseline_author(author: str) -> str:
    """Another person at the same domain, so the older change is never mistaken for the judge's."""
    domain = author.partition("@")[2] or "example.com"
    return f"platform-team@{re.sub(r'[^a-z0-9.-]', '', domain.lower()) or 'example.com'}"


def _controllers(problem: CustomProblem) -> list[SyncController]:
    if not problem.self_heal:
        return []
    return [SyncController(name="argocd", app="infra-mesh", path=CHANGE_REPOSITORY, self_heal=True, revert_within_seconds=30)]
