"""Checks on a reasoner's proposal.

A proposal is advice. These checks compare it with the stored records and
the change history, and a finding is attributed only when every one passes.
So a model that invents a record, names a change that does not exist, or
reads a failure against the proxy's own flag ends in review, not in a cause.
"""
import re
from dataclasses import dataclass, replace
from typing import Sequence

from chabagan.core.attribution.changes import Change, FieldChange
from chabagan.core.attribution.failure_modes import FAILURE_MODES, FailureMode
from chabagan.core.attribution.finding import Cause, Check, Evidence, RuledOut
from chabagan.core.attribution.reasoning import UNKNOWN_MODE, Citation, EvidencePacket, Proposal, ProposedField
from chabagan.core.attribution.signals import LOG, METRIC, SPAN, Signal, SignalGroup, collect_signals

_KIND_WORDS = {METRIC: "metric series", LOG: "log line", SPAN: "trace span"}


@dataclass(frozen=True)
class Records:
    """The stored records by id, and how the rules read each one."""

    kinds: dict[str, str]  # record id -> METRIC, LOG or SPAN
    texts: dict[str, str]  # record id -> everything the record says
    rule_signals: dict[str, Signal]  # record id -> the failure the rules read in it, if any


@dataclass(frozen=True)
class Reading:
    """A proposal turned into signals the attribution rules can work on."""

    group: SignalGroup | None  # None: the proposal names no known failure mode or no stored record
    checks: tuple[Check, ...]


def records_of(packet: EvidencePacket) -> Records:
    kinds, texts = {}, {}
    for series in packet.metrics:
        kinds[series.id], texts[series.id] = METRIC, f"{series.name} {' '.join(map(str, series.labels.values()))}"
    for line in packet.logs:
        kinds[line.id], texts[line.id] = LOG, f"{line.service} {line.message} {line.upstream_cluster}"
    for span in packet.spans:
        kinds[span.id], texts[span.id] = SPAN, f"{span.service} {' '.join(map(str, span.attributes.values()))}"
    signals = collect_signals(packet.metrics, packet.logs, packet.spans)
    return Records(kinds, texts, {signal.record_id: signal for signal in signals})


def read_proposal(
    proposal: Proposal, packet: EvidencePacket, records: Records, rule_groups: Sequence[SignalGroup]
) -> Reading:
    mode = next((mode for mode in FAILURE_MODES if mode.id == proposal.failure_mode), None)
    cited = [citation for citation in proposal.citations if citation.record_id in records.kinds]
    checks = [_known_failure_mode(proposal, mode), _cited_records_exist(proposal, records)]
    if mode is None or not cited:
        return Reading(None, tuple(checks))

    checks += [_agrees_with_the_proxy(mode, cited, records), _call_path_is_in_the_records(proposal, cited, packet, records)]
    signals = [_cited_signal(citation, mode, proposal, records) for citation in cited]
    signals += _uncited_rule_signals(mode, proposal, {citation.record_id for citation in cited}, rule_groups)
    return Reading(SignalGroup(mode=mode, subset=proposal.subset, signals=tuple(signals)), tuple(checks))


def cause_checks(proposal: Proposal, verified: Cause | None, changes: Sequence[Change]) -> list[Check]:
    """Is the change the proposal names real, and is it the one the rules can tie to this failure?"""
    proposed = proposal.cause
    if proposed is None:
        return []
    change = next((change for change in changes if change.id.lower() == proposed.change_event.strip().lower()), None)
    in_history = _in_history(proposed, change)
    if not in_history.passed:
        return [in_history]

    confirmed = verified is not None and verified.change is change
    fields = ", ".join(field.field for field in verified.fields) if confirmed else ""
    detail = (
        f"{change.object_ref} {fields} can produce this failure mode and its value is in effect"
        if confirmed
        else f"the rules cannot tie {change.id} to this failure: the field, its direction or the call path does not fit"
    )
    return [in_history, Check("The change can produce this failure", confirmed, detail)]


def evidence_checks(evidence: Sequence[Evidence], ruled_out: Sequence[RuledOut]) -> list[Check]:
    absent = [words for kind, words in _KIND_WORDS.items() if not any(item.kind == kind for item in evidence)]
    return [
        Check(
            "A metric, a log line and a trace span support it",
            not absent,
            f"no {' or '.join(absent)} shows this failure" if absent else "all three kinds of record are present",
        ),
        Check(
            "Another explanation is ruled out",
            bool(ruled_out),
            f"{len(ruled_out)} ruled out from the records" if ruled_out else "no other explanation could be ruled out",
        ),
    ]


def _known_failure_mode(proposal: Proposal, mode: FailureMode | None) -> Check:
    if mode:
        detail = mode.title
    elif proposal.failure_mode == UNKNOWN_MODE:
        detail = "the proposal could not match these failures to a failure mode"
    else:
        detail = f"'{proposal.failure_mode}' is not a failure mode the platform knows"
    return Check("The failure mode is a known one", mode is not None, detail)


def _cited_records_exist(proposal: Proposal, records: Records) -> Check:
    invented = [citation.record_id for citation in proposal.citations if citation.record_id not in records.kinds]
    if invented:
        return Check("Every cited record exists", False, f"not in the stored evidence: {', '.join(invented)}")
    if not proposal.citations:
        return Check("Every cited record exists", False, "the proposal cites no record")
    return Check("Every cited record exists", True, f"{len(proposal.citations)} cited, all stored")


def _agrees_with_the_proxy(mode: FailureMode, cited: Sequence[Citation], records: Records) -> Check:
    """The proxy's own flags and counters outrank a reading of the text."""
    name = "The reading agrees with the proxy's flags and counters"
    marked = [records.rule_signals[citation.record_id] for citation in cited if citation.record_id in records.rule_signals]
    if not marked:
        return Check(name, True, "no cited record carries a flag or counter; the mode rests on the wording of the records")
    agreeing = [signal for signal in marked if signal.mode is mode]
    if agreeing:
        return Check(name, True, f"{len(agreeing)} cited record(s) carry the mark of this failure mode")
    others = ", ".join(sorted({signal.mode.title for signal in marked}))
    return Check(name, False, f"the cited records are marked as: {others}")


def _call_path_is_in_the_records(
    proposal: Proposal, cited: Sequence[Citation], packet: EvidencePacket, records: Records
) -> Check:
    """An unknown service, or one no cited record mentions, is never accepted as part of the path."""
    name = "The call path is named in the cited records"
    text = " ".join(records.texts[citation.record_id] for citation in cited)
    for service in (proposal.caller, proposal.upstream):
        if service is None:
            continue
        if service not in packet.services:
            return Check(name, False, f"'{service}' is not in the service directory")
        if not _names(text, service):
            return Check(name, False, f"no cited record mentions {service}")
    pod = proposal.pod
    if pod and (pod in packet.services or not _names(text, pod)):
        return Check(name, False, f"no cited record names a pod '{pod}'")
    path = " calling ".join(part for part in (proposal.caller, proposal.upstream) if part)
    return Check(name, True, path or "the proposal names no service")


def _names(text: str, service: str) -> bool:
    """Whole names only: 'ledger-service' is not named by 'fx-ledger-service'."""
    return re.search(rf"(?<![\w-]){re.escape(service)}(?![\w-])", text) is not None


def _cited_signal(citation: Citation, mode: FailureMode, proposal: Proposal, records: Records) -> Signal:
    path = dict(caller=proposal.caller, upstream=proposal.upstream, subset=proposal.subset, pod=proposal.pod)
    rule_signal = records.rule_signals.get(citation.record_id)
    if rule_signal and rule_signal.mode is mode:
        # The rules read the same failure in this record: keep their count and wording, add the reasoner's.
        return replace(rule_signal, cited_as=citation.shows, **path)
    kind = records.kinds[citation.record_id]
    return Signal(mode=mode, kind=kind, record_id=citation.record_id, shows=citation.shows, cited_as=citation.shows, **path)


def _uncited_rule_signals(
    mode: FailureMode, proposal: Proposal, cited_ids: set[str], rule_groups: Sequence[SignalGroup]
) -> list[Signal]:
    """Records the rules read as the same failure, added so the finding is not thinner than the rules alone."""
    return [
        replace(signal, caller=proposal.caller, upstream=proposal.upstream, pod=proposal.pod)
        for group in rule_groups
        if group.mode is mode and group.subset == proposal.subset
        for signal in group.signals
        if signal.record_id not in cited_ids
    ]


def _in_history(proposed, change: Change | None) -> Check:
    name = "The named change is in the history"
    if change is None:
        return Check(name, False, f"no change event '{proposed.change_event}' is stored")
    if proposed.object_name != change.object_name:
        return Check(name, False, f"{change.id} changed {change.object_ref}, not {proposed.object_kind}/{proposed.object_name}")
    wrong = [field for field in proposed.fields if not _matches_a_field(field, change.fields)]
    if wrong or not proposed.fields:
        named = ", ".join(f"{field.field} {field.previous_value} → {field.current_value}" for field in wrong)
        return Check(name, False, f"{change.id} does not hold: {named or 'any field the proposal names'}")
    return Check(name, True, f"{change.id} on {change.object_ref}, fields and values as stored")


def _matches_a_field(proposed: ProposedField, stored: Sequence[FieldChange]) -> bool:
    return any(
        proposed.field in (field.field, field.leaf)
        and _same_value(proposed.previous_value, field.previous_value)
        and _same_value(proposed.current_value, field.current_value)
        for field in stored
    )


def _same_value(left: object, right: object) -> bool:
    try:
        return float(left) == float(right)
    except (TypeError, ValueError):
        return str(left).strip() == str(right).strip()
