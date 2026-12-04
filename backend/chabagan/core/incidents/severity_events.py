"""Severity on the incident: set by the platform from the impact, or changed by a human with a reason.

Once a human has set the severity, the platform no longer changes it.
"""
from chabagan.core.impact.assess import Impact
from chabagan.core.impact.severity import SEVERITIES, decide_severity
from chabagan.core.incidents import history as h
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.errors import InvalidInput
from chabagan.core.incidents.incident import CONFIRMED, CORRECTED, PROPOSED, Incident
from chabagan.core.roles import Account


def record_impact(draft: Draft, impact: Impact, platform: Account) -> None:
    severity = impact.severity
    note = f"Severity {severity.severity}: {severity.reason} Blast radius: {impact.blast_radius.scope} {impact.blast_radius.scope_name}."
    draft.add(h.SEVERITY_CHANGED, platform, note, data=impact.record())


def reassess_after_cause(draft: Draft, incident: Incident, has_cause: bool, ladder, platform: Account) -> None:
    """A cause named or declined can change the severity (UNATTRIBUTED <-> SEV-2). A human's choice stands."""
    if incident.severity_set_by_human or incident.blast_radius is None or incident.indicator is None:
        return
    decision = decide_severity(incident.indicator, incident.blast_radius, has_cause, ladder)
    if decision.severity == incident.severity:
        return
    note = f"Severity {incident.severity} -> {decision.severity} after the cause changed: {decision.reason}"
    draft.add(h.SEVERITY_CHANGED, platform, note, data={**decision.record(), "previous": incident.severity})


def check_severity_change(severity: str | None, reason: str | None) -> None:
    if severity not in SEVERITIES:
        raise InvalidInput(f"severity must be one of: {', '.join(SEVERITIES)}.", f"'{severity}' is not a severity.")
    if not (reason and reason.strip()):
        raise InvalidInput("reason is required to change the severity.", "Say why the severity should change.")


def record_human_severity(draft: Draft, incident: Incident, severity: str, reason: str, account: Account) -> None:
    note = f"{account.id} changed the severity {incident.severity} -> {severity}. Reason: {reason}"
    data = {"severity": severity, "reason": reason, "previous": incident.severity, "threshold": incident.severity_threshold}
    draft.add(h.SEVERITY_CHANGED, account, note, data=data)


def has_cause(cause_state: str) -> bool:
    return cause_state in (PROPOSED, CONFIRMED, CORRECTED)
