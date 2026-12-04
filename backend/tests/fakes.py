"""In-memory stand-ins for the stores and for the model, so attribution can be tested on made-up telemetry."""
from datetime import datetime, timedelta

from chabagan.core.attribution.reasoning import ReasoningResult, ReasoningTrace, ReasoningUnavailable
from chabagan.core.model import DatasetContents


class FakeTelemetry:
    """Implements the MetricsQuery, LogQuery, TraceQuery and ChangeEvent ports over one dataset."""

    def __init__(self, contents: DatasetContents):
        self._contents = contents

    def list_datasets(self):
        return [self._contents.dataset]

    def get_dataset(self, dataset_id: str):
        return self._contents.dataset if dataset_id == self._contents.dataset.id else None

    def request_observations(self, dataset_id: str, service: str, start: datetime, end: datetime):
        return [r for r in self._contents.requests if r.service == service and start <= r.timestamp < end]

    def request_counts(self, dataset_id: str):
        counts: dict[str, int] = {}
        for request in self._contents.requests:
            counts[request.service] = counts.get(request.service, 0) + 1
        return counts

    def metric_series(self, dataset_id: str):
        return list(self._contents.metric_series)

    def service_directory(self, dataset_id: str):
        return list(self._contents.services)

    def log_lines(self, dataset_id: str):
        return list(self._contents.log_lines)

    def trace_spans(self, dataset_id: str):
        return list(self._contents.trace_spans)

    def config_revisions(self, dataset_id: str):
        return list(self._contents.config_revisions)

    def remediation_attempts(self, dataset_id: str):
        return list(self._contents.remediation_attempts)

    def canary_routes(self, dataset_id: str):
        return list(self._contents.canary_routes)

    def controllers(self, dataset_id: str):
        return list(self._contents.controllers)

    def change_records(self, dataset_id: str):
        return list(self._contents.change_records)

    def counter_series(self, dataset_id: str):
        return list(self._contents.counter_series)

    def dataset_context(self, dataset_id: str):
        return dict(self._contents.context)


class ScriptedReasoner:
    """A stand-in for the model: it answers with the proposals it was given, or fails on purpose."""

    def __init__(self, *proposals, unavailable: str | None = None):
        self._proposals = proposals
        self._unavailable = unavailable
        self.packets = []  # every packet it was asked about

    def propose_attribution(self, packet):
        self.packets.append(packet)
        if self._unavailable:
            raise ReasoningUnavailable(self._unavailable)
        return ReasoningResult(self._proposals, ReasoningTrace(reasoner="model", model="scripted", request="", response=""))


class FixedClock:
    """A clock that moves only when the test moves it."""

    def __init__(self, now: datetime):
        self.current = now

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta) -> None:
        self.current += timedelta(**delta)
