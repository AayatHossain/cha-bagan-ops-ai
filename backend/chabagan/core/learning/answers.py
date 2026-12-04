"""Turn what an attribution engine found into a calibration answer.

The request-row engine (Part I) is measured here. A Part II engine only has to
return the same AttributionAnswer, or a finding record in the incident's
shape, to be measured by the same harness.
"""
from typing import Callable

from chabagan.core.attribution.attribute import attribute
from chabagan.core.attribution.finding import Finding
from chabagan.core.counter_attribution.incident import finding_record
from chabagan.core.incidents.detection import detect
from chabagan.core.learning.calibration import AttributionAnswer
from chabagan.core.observe import observe
from chabagan.core.ports import ChangeEvent, LogQuery, MetricsQuery, Reasoning, TraceQuery
from chabagan.core.slo_config import SloConfig


def answer_from_finding(dataset_id: str, finding: Finding | None, known_ids: frozenset[str]) -> AttributionAnswer:
    """The lead finding's verdict. Only an attributed cause counts as naming one; a candidate in review does not."""
    if finding is None or not finding.attributed or finding.cause is None:
        cited = tuple((item.kind, item.record_id) for item in finding.evidence) if finding else ()
        return AttributionAnswer(dataset_id, None, None, (), cited, known_ids)
    change = finding.cause.change
    return AttributionAnswer(
        dataset_id=dataset_id,
        change_event=change.id,
        object=change.object_ref,
        fields=tuple(item.field for item in finding.cause.fields),
        cited=tuple((item.kind, item.record_id) for item in finding.evidence),
        known_ids=known_ids,
    )


def answer_from_record(dataset_id: str, record: dict | None, known_ids: frozenset[str], dependency: str | None = None) -> AttributionAnswer:
    """The same, from a finding record (the shape stored on an incident and returned by the API)."""
    cited = tuple((item["kind"], item["record_id"]) for item in (record or {}).get("evidence", []))
    cause = (record or {}).get("cause") if (record or {}).get("verdict") == "attributed" else None
    if cause is None:
        return AttributionAnswer(dataset_id, None, None, (), cited, known_ids, dependency)
    fields = tuple(item["field"] for item in cause.get("fields", []))
    return AttributionAnswer(dataset_id, cause.get("change_event"), cause.get("object"), fields, cited, known_ids, dependency)


def request_row_answers(
    metrics: MetricsQuery,
    logs: LogQuery,
    traces: TraceQuery,
    changes: ChangeEvent,
    config: SloConfig,
    reasoning: Reasoning,
) -> Callable[[str], AttributionAnswer | None]:
    """The Part I engine (Observe, then Attribute) as a calibration answer function. None for data it cannot read."""

    def answer(dataset_id: str) -> AttributionAnswer | None:
        dataset = metrics.get_dataset(dataset_id)
        if dataset is None or not metrics.request_counts(dataset_id):
            return None  # no request rows: a counter engine has to answer for this dataset
        report = observe(dataset, config, metrics)
        attribution = attribute(report, config, metrics, logs, traces, changes, reasoning)
        known = frozenset(
            [*(item.id for item in attribution.metric_series), *(item.id for item in attribution.log_lines),
             *(item.id for item in attribution.trace_spans)]
        )
        by_service = {item.service: item for item in attribution.services}
        for observation in report.services:
            found = by_service.get(observation.slo.service)
            if found is not None:
                return answer_from_finding(dataset_id, detect(observation, found.findings).lead, known)
        return answer_from_finding(dataset_id, None, known)

    return answer


def first_answer(*engines: Callable[[str], AttributionAnswer | None]) -> Callable[[str], AttributionAnswer | None]:
    """Ask each engine in turn; the first that can read the dataset answers."""

    def answer(dataset_id: str) -> AttributionAnswer | None:
        for engine in engines:
            found = engine(dataset_id)
            if found is not None:
                return found
        return None

    return answer


def counter_answers(incidents) -> Callable[[str], AttributionAnswer | None]:
    """The Part II engine (counter attribution, R10) as a calibration answer function. None for request-row data."""

    def answer(dataset_id: str) -> AttributionAnswer | None:
        if incidents.telemetry.metrics.get_dataset(dataset_id) is None or not incidents.is_counter_dataset(dataset_id):
            return None
        analysis = incidents.counter_analysis_for(dataset_id)
        telemetry = incidents.telemetry
        known = frozenset(
            [*(item.id for item in telemetry.metrics.counter_series(dataset_id)),
             *(item.id for item in telemetry.logs.log_lines(dataset_id)),
             *(item.id for item in telemetry.traces.trace_spans(dataset_id))]
        )
        record = finding_record(analysis, analysis.caller or "")
        return answer_from_record(dataset_id, record, known, analysis.dependency)

    return answer
