"""Severity from the statement's table (Section 3), with the reason and the threshold shown.

There is no score. In order:
- SEV-1: user-visible failures burn the budget above the page threshold (a paging tier fired);
- SEV-2: the failures are confined to a subset (one pod, one canary subset, one route);
- SEV-3: no user-visible failure was measured;
- UNATTRIBUTED: user-visible failures below the page threshold, and no cause the evidence supports;
- SEV-2: otherwise, a degradation below the page threshold with a cause.
The number of errors a service logged never raises it.
"""
from dataclasses import asdict, dataclass
from typing import Sequence

from chabagan.core.impact.blast_radius import CONFINED_SCOPES
from chabagan.core.incidents.records import duration_text
from chabagan.core.slo_config import BurnTier

SEV_1, SEV_2, SEV_3, UNATTRIBUTED = "SEV-1", "SEV-2", "SEV-3", "UNATTRIBUTED"
SEVERITIES = (SEV_1, SEV_2, SEV_3, UNATTRIBUTED)
PAGE = "page"


@dataclass(frozen=True)
class SeverityDecision:
    severity: str
    reason: str
    threshold: str  # the page threshold it was judged against

    def record(self) -> dict:
        return asdict(self)


def decide_severity(indicator: dict, blast: dict, has_cause: bool, ladder: Sequence[BurnTier]) -> SeverityDecision:
    threshold = page_threshold(ladder)
    paging = [tier for tier in indicator["fired_tiers"] if tier["action"] == PAGE]
    failures = indicator["user_visible_errors"]
    burn = f"{indicator['burn_rate']:.1f}x"
    if paging and failures:
        tier = paging[0]
        reason = (
            f"User-visible failures burn the budget at {tier['long_burn']:.1f}x over {tier['long']} and "
            f"{tier['short_burn']:.1f}x over {tier['short']}, at or above the page threshold of tier {tier['tier']} ({tier['factor']:g}x)."
        )
        return SeverityDecision(SEV_1, reason, threshold)
    if blast["scope"] in CONFINED_SCOPES:
        reason = f"The failures are confined to one {blast['scope']} ({blast['scope_name']}); the burn rate {burn} is below the page threshold."
        return SeverityDecision(SEV_2, reason, threshold)
    if not failures:
        return SeverityDecision(SEV_3, "An anomaly with no measured user-visible failure.", threshold)
    if not has_cause:
        reason = f"User-visible failures below the page threshold (burn {burn}), and the evidence supports no specific cause yet."
        return SeverityDecision(UNATTRIBUTED, reason, threshold)
    reason = f"A degradation of {blast['scope_name']} below the page threshold (burn {burn}), with an attributed cause."
    return SeverityDecision(SEV_2, reason, threshold)


def page_threshold(ladder: Sequence[BurnTier]) -> str:
    tiers = [tier for tier in ladder if tier.action == PAGE]
    if not tiers:
        return "No tier pages in this configuration."
    return "; ".join(
        f"tier {tier.tier}: {duration_text(tier.long_window)} and {duration_text(tier.short_window)} windows at or above {tier.factor:g}x"
        for tier in tiers
    )
