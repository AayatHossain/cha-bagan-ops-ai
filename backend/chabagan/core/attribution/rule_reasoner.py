"""The deterministic reasoner: it reads only what the rules can read.

Response flags, status codes, counters and a few known log phrases name the
failure mode; the change history is searched for the one change that can
produce it. It is the fallback when the model is unavailable, and it cannot
read a log line that is worded in a way the catalogue does not list.
"""
from typing import Sequence

from chabagan.core.attribution.changes import Change, fitting_changes, live_changes
from chabagan.core.attribution.finding import ATTRIBUTED, NEEDS_REVIEW
from chabagan.core.attribution.reasoning import (
    Citation,
    EvidencePacket,
    Proposal,
    ProposedCause,
    ProposedField,
    ReasoningResult,
    ReasoningTrace,
)
from chabagan.core.attribution.signals import SignalGroup, collect_signals, group_signals

RULES = "rules"


class RuleReasoner:
    def propose_attribution(self, packet: EvidencePacket) -> ReasoningResult:
        live = live_changes(packet.changes, packet.evaluated_at)
        proposals = tuple(_proposal(group, packet, live) for group in rule_groups(packet))
        return ReasoningResult(proposals, ReasoningTrace(reasoner=RULES, model=None, request="", response=""))


def rule_groups(packet: EvidencePacket) -> list[SignalGroup]:
    """The failures the rules can read in the packet that concern its service."""
    groups = group_signals(collect_signals(packet.metrics, packet.logs, packet.spans))
    return [group for group in groups if _concerns(group, packet)]


def _concerns(group: SignalGroup, packet: EvidencePacket) -> bool:
    """A failure concerns a service when the service saw it, was called, or is measured where it happened."""
    named = {group.caller, group.upstream} - {None}
    return not named or bool(named & {packet.service, packet.measured_at})


def _proposal(group: SignalGroup, packet: EvidencePacket, live: Sequence[Change]) -> Proposal:
    on_path = {group.caller, group.upstream} - {None}
    fitting, _off_path = fitting_changes(group.mode, group.subset, on_path, live, packet.logs, packet.services)
    cause = _cause(*fitting[0]) if len(fitting) == 1 else None
    return Proposal(
        failure_mode=group.mode.id,
        caller=group.caller,
        upstream=group.upstream,
        subset=group.subset,
        pod=group.pod,
        verdict=ATTRIBUTED if cause else NEEDS_REVIEW,
        cause=cause,
        citations=tuple(Citation(signal.record_id, signal.shows) for signal in group.signals),
        narrative="",
    )


def _cause(change: Change, fields) -> ProposedCause:
    return ProposedCause(
        object_kind=change.object_kind,
        object_name=change.object_name,
        change_event=change.id,
        fields=tuple(ProposedField(field.field, field.previous_value, field.current_value) for field in fields),
    )
