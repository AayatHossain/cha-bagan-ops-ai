"""Plain data records shared across the domain core."""
from dataclasses import dataclass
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
        return service in self.labels.values() or self._envoy_upstream() == service

    def _envoy_upstream(self) -> str:
        """The service an Envoy cluster label points at: 'outbound|8080||ledger-service.payments.svc...'."""
        host = self.labels.get("cluster", "").rpartition("|")[2]
        return host.partition(".")[0]


@dataclass(frozen=True)
class ServiceEntry:
    """One line of the service directory: who owns a service and whether users reach it."""

    id: str
    owner: str
    edge_path: bool


@dataclass(frozen=True)
class DatasetContents:
    """Everything one replay stores."""

    dataset: Dataset
    requests: Sequence[RequestObservation]
    metric_series: Sequence[MetricSeries] = ()
    services: Sequence[ServiceEntry] = ()
