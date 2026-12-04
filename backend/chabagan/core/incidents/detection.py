"""Detection (statement Section 3): the platform decides by itself whether a replay holds an incident.

"Loading a fixture is not the same as detecting an incident in it." A firing
ladder tier always opens an incident, and its action (page or ticket) is the
notification. A failure with no budget burn, such as a failing canary or a
crashing pod, still opens one, as a ticket. Otherwise the replay is recorded
as healthy, with the reason.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.attribution.finding import USER_VISIBLE, Finding
from chabagan.core.incidents.records import duration_text
from chabagan.core.observe import ServiceObservation

PAGE = "page"
TICKET = "ticket"


@dataclass(frozen=True)
class Detection:
    opens: bool
    notify: str | None  # the action of the most urgent firing tier, or TICKET for a failure that does not burn
    reason: str
    lead: Finding | None  # the finding the incident is about


def detect(observation: ServiceObservation, findings: Sequence[Finding]) -> Detection:
    service = observation.slo.service
    fired = observation.fired_tiers
    if fired:
        tier = fired[0]  # the lowest-numbered tier is the most urgent
        reason = (
            f"Tier {tier.tier.tier} fired: the {duration_text(tier.long.window)} window burns at {tier.long.burn_rate:.1f}x and the "
            f"{duration_text(tier.short.window)} window at {tier.short.burn_rate:.1f}x, both at or above {tier.tier.factor:g}x."
        )
        return Detection(True, tier.tier.action, reason, _lead(findings, user_visible=True))

    failing = [finding for finding in findings if finding.mode is not None]
    if failing:
        lead = failing[0]
        reason = (
            f"No ladder tier fired at {service}, but {lead.affected.failed:,} requests failed "
            f"({lead.mode.title.lower()}{_where(lead)}). A failure that does not burn the budget is still raised."
        )
        return Detection(True, TICKET, reason, lead)

    return Detection(False, None, f"No ladder tier fired and no failure signal was found for {service}.", None)


def _lead(findings: Sequence[Finding], user_visible: bool) -> Finding | None:
    """The finding about the user-visible failures, since those are what fired the ladder."""
    visible = [finding for finding in findings if finding.affected.population == USER_VISIBLE]
    if user_visible and visible:
        return visible[0]
    return findings[0] if findings else None


def _where(finding: Finding) -> str:
    if finding.pod:
        return f" on pod {finding.pod}"
    if finding.subset:
        return f" on the {finding.subset} subset"
    return ""

