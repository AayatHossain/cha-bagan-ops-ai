"""Ports: what the domain core needs from the outside world.

The core depends on these interfaces only. Adapters implement them.
"""
from datetime import datetime
from typing import Protocol

from chabagan.core.model import Dataset, MetricSeries, RequestObservation, ServiceEntry


class MetricsQuery(Protocol):
    """Read access to stored request telemetry."""

    def list_datasets(self) -> list[Dataset]: ...

    def get_dataset(self, dataset_id: str) -> Dataset | None: ...

    def request_observations(
        self, dataset_id: str, service: str, start: datetime, end: datetime
    ) -> list[RequestObservation]:
        """Requests of one service with start <= timestamp < end."""
        ...

    def request_counts(self, dataset_id: str) -> dict[str, int]:
        """How many request observations are stored for each service."""
        ...

    def metric_series(self, dataset_id: str) -> list[MetricSeries]: ...

    def service_directory(self, dataset_id: str) -> list[ServiceEntry]: ...
