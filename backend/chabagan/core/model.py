"""Plain data records shared across the domain core."""
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Mapping, Sequence


@dataclass(frozen=True)
class RequestObservation:
    """One request seen on the edge request path (statement Section 10)."""

    id: str
    timestamp: datetime  # timezone-aware, kept in UTC
    route: str
    service: str
    outcome: str  # "success" or "error"
    attempt_number: int  # 1 is the original request, 2 and above are retries
    is_canary: bool
    mesh_rejected: bool  # shed by the mesh's local rate limiter
    latency_ms: int

    @property
    def failed(self) -> bool:
        return self.outcome != "success"


@dataclass(frozen=True)
class Dataset:
    """One replayed set of telemetry, for example fixture scenario A."""

    id: str  # "<reading>/<scenario>", for example "part1/A"
    scenario: str
    reading: str  # "part1" (statement as written) or "corrected" (Section 17)
    title: str
    window_start: datetime
    window_end: datetime


@dataclass(frozen=True)
class MetricSeries:
    """One metric value over a window, as the mesh or the cluster reported it."""

    id: str  # for example "MET-D1"
    name: str
    labels: Mapping[str, str]
    window_start: datetime
    window_end: datetime
    value: float

    def names_service(self, service: str) -> bool:
        """True when a label names exactly this service.

        Matching is exact on purpose: 'fx-rates-service' must not match
        'fx-rates-cache', and a pod or canary deployment is not the service.
        """
        return service in self.labels.values() or envoy_upstream(self.labels.get("cluster")) == service


def envoy_upstream(cluster: str | None) -> str | None:
    """The service an Envoy cluster name points at: 'outbound|8080||ledger-service.payments.svc...'."""
    host = (cluster or "").rpartition("|")[2]
    return host.partition(".")[0] or None


@dataclass(frozen=True)
class ServiceEntry:
    """One line of the service directory: who owns a service and whether users reach it."""

    id: str
    owner: str
    edge_path: bool


@dataclass(frozen=True)
class LogLine:
    """One log line. The message is kept exactly as the proxy or the service wrote it."""

    id: str
    timestamp: datetime
    service: str
    level: str
    message: str
    trace_id: str | None
    # The corrected fixtures add these; older data leaves them empty.
    response_flags: str | None = None
    upstream_cluster: str | None = None
    request_id: str | None = None
    reporter: str | None = None

    @property
    def fields(self) -> Mapping[str, object]:
        """The message as key-value pairs when it is a JSON object, else the text under 'msg'."""
        try:
            parsed = json.loads(self.message)
        except ValueError:
            parsed = None
        return parsed if isinstance(parsed, dict) else {"msg": self.message}

    @property
    def text(self) -> str:
        """The human-readable part of the message."""
        return str(self.fields.get("msg", self.message))


@dataclass(frozen=True)
class TraceSpan:
    """One span of a trace: one service handling, or calling out for, one request."""

    id: str
    trace_id: str
    span_id: str
    parent_span_id: str | None
    service: str
    span_kind: str  # SERVER: the service received the call. CLIENT: the service made the call.
    status_code: str  # "OK" or "ERROR"
    attributes: Mapping[str, object]

    @property
    def failed(self) -> bool:
        return self.status_code == "ERROR"


@dataclass(frozen=True)
class ConfigRevision:
    """One field of one control-plane object changed by one commit."""

    id: str
    repository: str
    path: str
    object_kind: str
    object_name: str
    field: str
    previous_value: str
    current_value: str
    commit_sha: str
    author: str
    committed_at: datetime
    message: str
    is_emergency: bool
    # Recorded separately from the commit time (statement Section 17, item 10).
    merged_at: datetime | None = None
    synced_at: datetime | None = None


@dataclass(frozen=True)
class RemediationAttempt:
    """A change applied to the running cluster by a remediation, outside the Git history."""

    at: datetime
    action: str  # for example "roll_back"
    target: str  # "Kind/name" of the object it changed
    applied_value: str
    note: str


@dataclass(frozen=True)
class CanaryRoute:
    """A route that sends a share of traffic to a canary subset."""

    route: str  # "Kind/name" of the routing object
    subset: str
    weight_percent: float


@dataclass(frozen=True)
class SyncController:
    """A GitOps controller that applies a repository path to the cluster (Argo CD, Flux)."""

    name: str
    app: str
    path: str  # the repository path it applies, for example "infra/mesh"
    self_heal: bool  # True: it reverts any out-of-band change to what Git holds
    revert_within_seconds: int | None
    kind: str = "argocd"  # "argocd", or a Flux "Kustomization"
    interval_seconds: int | None = None  # how often it reconciles (Flux), when it does so on a timer


@dataclass(frozen=True)
class CounterSeries:
    """One time series: a cumulative counter or a gauge, one point per step. None marks a scrape gap."""

    id: str
    name: str
    labels: Mapping[str, str]
    kind: str  # "counter" or "gauge"
    start: datetime  # the time of the first point
    step_seconds: int
    values: tuple[float | None, ...]


@dataclass(frozen=True)
class ChangeRecord:
    """One change from any source: git, gitops (Argo CD, Flux), the Kubernetes audit log or a feature flag."""

    id: str
    source: str  # "git", "gitops", "k8s_audit" or "feature_flag"
    at: datetime
    actor: str | None  # who made it: the author, the user, the controller or the flag's actor
    target: str | None  # what it changed, for example "DestinationRule/ledger-service" or "flag/ledger.strict-idempotency"
    field: str | None
    previous: str | None
    current: str | None
    message: str
    details: Mapping[str, object]  # everything else the source recorded: merged_by, signed, verb, result, change_record, ...


@dataclass(frozen=True)
class DatasetContents:
    """Everything one replay stores."""

    dataset: Dataset
    requests: Sequence[RequestObservation]
    metric_series: Sequence[MetricSeries] = ()
    services: Sequence[ServiceEntry] = ()
    log_lines: Sequence[LogLine] = ()
    trace_spans: Sequence[TraceSpan] = ()
    config_revisions: Sequence[ConfigRevision] = ()
    remediation_attempts: Sequence[RemediationAttempt] = ()
    canary_routes: Sequence[CanaryRoute] = ()
    controllers: Sequence[SyncController] = ()
    counter_series: Sequence[CounterSeries] = ()
    change_records: Sequence[ChangeRecord] = ()
    context: Mapping[str, object] = field(default_factory=dict)  # mesh mode, protocol, stats matcher, sync windows, waypoints
