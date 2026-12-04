"""HTTP routes for Learn (R14): calibration, the post-incident review, and the corrections the platform reuses.

Not registered by itself: create_app includes it with
    app.include_router(learning_router(...))
"""
from typing import Callable, Mapping

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from chabagan.core.incidents.service import IncidentService
from chabagan.core.learning.calibration import AttributionAnswer, CalibrationReport, Expectation, calibrate
from chabagan.core.learning.corrections import Correction, corrections_from, reconsider
from chabagan.core.learning.review import write_review


def learning_router(
    incidents: IncidentService,
    answer_for: Callable[[str], AttributionAnswer | None],
    expectations: Callable[[], Mapping[str, Expectation]],
    utc_offset: Callable[[], str],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/learning/calibration")
    def calibration():
        """Attribution precision, correct abstention and evidence-path validity, against the expectations file."""
        return calibration_to_json(calibrate(expectations(), answer_for))

    @router.get("/api/learning/corrections")
    def corrections():
        """Every cause a person corrected; later incidents of the same service and failure mode reuse them."""
        return [correction_to_json(item) for item in corrections_from(incidents.incidents())]

    @router.get("/api/incidents/{incident_id}/review")
    def review(incident_id: str, format: str = "json"):
        """The post-incident review, written from the incident's history."""
        text = write_review(incidents.incident(incident_id), utc_offset())
        if format == "markdown":
            return PlainTextResponse(text, media_type="text/markdown")
        return {"incident_id": incident_id, "markdown": text}

    @router.get("/api/incidents/{incident_id}/learned")
    def learned(incident_id: str):
        """Whether an earlier correction changes what the platform would decide on this incident, and which one."""
        incident = incidents.incident(incident_id)
        result = reconsider(incident.lead_finding, incident.service, corrections_from(incidents.incidents()), incident.id)
        return {
            "outcome": result.outcome,
            "changed": result.changed,
            "note": result.note,
            "proposed": result.proposed,
            "based_on": [correction_to_json(item) for item in result.based_on],
        }

    return router


def calibration_to_json(report: CalibrationReport) -> dict:
    return {
        "attribution_precision": report.attribution_precision,
        "correct_abstention_rate": report.correct_abstention_rate,
        "evidence_path_validity": report.evidence_path_validity,
        "accuracy": report.accuracy,
        "not_measured": list(report.not_measured),
        "scores": [
            {"dataset_id": score.dataset_id, "expected": score.expected, "answered": score.answered, "correct": score.correct,
             "evidence_valid": score.evidence_valid, "note": score.note}
            for score in report.scores
        ],
    }


def correction_to_json(correction: Correction) -> dict:
    return {
        "incident_id": correction.incident_id,
        "service": correction.service,
        "mode": correction.mode,
        "rejected": correction.rejected,
        "chosen": correction.chosen,
        "chosen_object": correction.chosen_object,
        "by": correction.by,
        "reason": correction.reason,
        "at": correction.at.isoformat(),
        "summary": correction.describe(),
    }
