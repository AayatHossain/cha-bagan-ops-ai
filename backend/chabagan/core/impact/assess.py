"""Puts the blast radius, the amplification and the severity together for one incident."""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.impact.amplification import Amplification, retry_amplification
from chabagan.core.impact.blast_radius import BlastRadius, blast_radius
from chabagan.core.impact.dependencies import dependency_graph
from chabagan.core.impact.severity import SeverityDecision, decide_severity
from chabagan.core.model import RequestObservation, TraceSpan
from chabagan.core.observe import ServiceObservation
from chabagan.core.slo_config import SloConfig


@dataclass(frozen=True)
class Impact:
    blast_radius: BlastRadius
    amplification: Amplification
    severity: SeverityDecision

    def record(self) -> dict:
        return {
            **self.severity.record(),
            "blast_radius": self.blast_radius.record(),
            "amplification": self.amplification.record(),
        }


def assess_impact(
    observation: ServiceObservation,
    indicator: dict,
    lead: dict | None,
    has_cause: bool,
    visible_requests: Sequence[RequestObservation],
    spans: Sequence[TraceSpan],
    directory: Sequence[str],
    config: SloConfig,
) -> Impact:
    """indicator and lead are the records stored on the incident, so a later reassessment reads the same facts."""
    slo = observation.slo
    entry_edges = [(slo.measured_at, slo.service)] if slo.measured_at != slo.service else []
    graph = dependency_graph(spans, entry_edges)
    radius = blast_radius(lead, slo.service, slo.measured_at, indicator, visible_requests, graph, directory)
    return Impact(
        blast_radius=radius,
        amplification=retry_amplification(observation.retry_counters, indicator),
        severity=decide_severity(indicator, radius.record(), has_cause, config.burn_rate_ladder),
    )
