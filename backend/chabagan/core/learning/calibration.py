"""Calibration of the attribution (statement R14): attribution precision, correct abstention, evidence-path validity.

Any attribution engine can be measured: it only has to answer, per dataset,
which change it named (or that it abstained) and which records it cited.
The expected outcomes come from an expectations file, not from the code.
"""
from dataclasses import dataclass, field
from typing import Callable, Mapping

CAUSE, ABSTAIN, OUTSIDE_MESH = "cause", "abstain", "outside_mesh"
EVIDENCE_KINDS = ("metric", "log", "span")  # a valid evidence path cites one of each


@dataclass(frozen=True)
class AttributionAnswer:
    """What one engine concluded for one dataset."""

    dataset_id: str
    change_event: str | None  # the change it named; None when it named none
    object: str | None  # the object (or flag, or config map) it named
    fields: tuple[str, ...]
    cited: tuple[tuple[str, str], ...]  # (kind, record id) of every record the claim rests on
    known_ids: frozenset[str]  # every record id that exists in the dataset
    dependency: str | None = None  # a component outside the mesh it named instead of a change

    @property
    def named_a_cause(self) -> bool:
        return self.change_event is not None or self.object is not None


@dataclass(frozen=True)
class Expectation:
    expect: str  # CAUSE, ABSTAIN or OUTSIDE_MESH
    change_event: str | None = None
    object: str | None = None
    field: str | None = None
    also_accept: tuple[str, ...] = ()  # other objects that count as the right answer
    must_not_blame: tuple[str, ...] = ()  # changes a correct answer never names
    dependency_contains: str | None = None


@dataclass(frozen=True)
class DatasetScore:
    dataset_id: str
    expected: str
    answered: str
    correct: bool
    evidence_valid: bool | None  # None when no cause was named
    note: str = ""


@dataclass(frozen=True)
class CalibrationReport:
    scores: tuple[DatasetScore, ...]
    attribution_precision: float | None  # right causes / causes named
    correct_abstention_rate: float | None  # stayed silent / datasets where no change should be named
    evidence_path_validity: float | None  # named causes citing only real records, with a metric, a log line and a span
    not_measured: tuple[str, ...] = field(default_factory=tuple)  # datasets the engine could not read

    @property
    def accuracy(self) -> float | None:
        return _share(sum(score.correct for score in self.scores), len(self.scores))


def load_expectations(data: Mapping) -> dict[str, Expectation]:
    return {
        dataset_id: Expectation(
            expect=item["expect"],
            change_event=item.get("change_event"),
            object=item.get("object"),
            field=item.get("field"),
            also_accept=tuple(item.get("also_accept") or ()),
            must_not_blame=tuple(item.get("must_not_blame") or ()),
            dependency_contains=item.get("dependency_contains"),
        )
        for dataset_id, item in data["datasets"].items()
    }


def calibrate(expectations: Mapping[str, Expectation], answer_for: Callable[[str], AttributionAnswer | None]) -> CalibrationReport:
    scores, not_measured = [], []
    for dataset_id, expectation in expectations.items():
        answer = answer_for(dataset_id)
        if answer is None:
            not_measured.append(dataset_id)
            continue
        scores.append(_score(expectation, answer))
    return _report(scores, expectations, not_measured)


def _score(expectation: Expectation, answer: AttributionAnswer) -> DatasetScore:
    correct, note = _judge(expectation, answer)
    valid = evidence_path_valid(answer) if answer.named_a_cause else None
    expected = expectation.expect if expectation.expect != CAUSE else f"cause {expectation.change_event or expectation.object}"
    return DatasetScore(answer.dataset_id, expected, _describe(answer), correct, valid, note)


def _judge(expectation: Expectation, answer: AttributionAnswer) -> tuple[bool, str]:
    if answer.change_event and answer.change_event in expectation.must_not_blame:
        return False, f"named {answer.change_event}, which a correct answer never names"
    if expectation.expect == ABSTAIN:
        return (not answer.named_a_cause), "" if not answer.named_a_cause else "named a cause where none is supported"
    if expectation.expect == OUTSIDE_MESH:
        if answer.named_a_cause:
            return False, "named a mesh change where the cause is outside the mesh"
        wanted = (expectation.dependency_contains or "").lower()
        found = (answer.dependency or "").lower()
        return (bool(found) and wanted in found), "" if found else "named no dependency outside the mesh"
    if not answer.named_a_cause:
        return False, "abstained where the evidence supports a cause"
    return _matches(expectation, answer)


def _matches(expectation: Expectation, answer: AttributionAnswer) -> tuple[bool, str]:
    objects = {expectation.object, *expectation.also_accept} - {None}
    if objects and answer.object not in objects:
        return False, f"named {answer.object}, expected {expectation.object}"
    if expectation.change_event and answer.change_event != expectation.change_event and answer.object == expectation.object:
        return False, f"named change {answer.change_event}, expected {expectation.change_event}"
    if expectation.field and expectation.field not in answer.fields:
        return False, f"did not name the field {expectation.field}"
    return True, ""


def evidence_path_valid(answer: AttributionAnswer) -> bool:
    """Every cited record exists, and the claim rests on at least one metric, one log line and one span."""
    if not answer.cited:
        return False
    exists = all(record_id in answer.known_ids for _kind, record_id in answer.cited)
    kinds = {kind for kind, _record_id in answer.cited}
    return exists and all(kind in kinds for kind in EVIDENCE_KINDS)


def _report(scores: list[DatasetScore], expectations: Mapping[str, Expectation], not_measured: list[str]) -> CalibrationReport:
    named = [score for score in scores if score.evidence_valid is not None]
    silent_expected = [score for score in scores if expectations[score.dataset_id].expect in (ABSTAIN, OUTSIDE_MESH)]
    return CalibrationReport(
        scores=tuple(scores),
        attribution_precision=_share(sum(score.correct for score in named), len(named)),
        correct_abstention_rate=_share(sum(score.evidence_valid is None for score in silent_expected), len(silent_expected)),
        evidence_path_validity=_share(sum(bool(score.evidence_valid) for score in named), len(named)),
        not_measured=tuple(not_measured),
    )


def _describe(answer: AttributionAnswer) -> str:
    if answer.named_a_cause:
        fields = ", ".join(answer.fields)
        return f"{answer.object} ({answer.change_event or 'no change id'}){': ' + fields if fields else ''}"
    return f"no cause; outside the mesh: {answer.dependency}" if answer.dependency else "no cause (abstained)"


def _share(part: int, whole: int) -> float | None:
    return part / whole if whole else None

