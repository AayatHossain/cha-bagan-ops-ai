"""The service level indicator (R1): how many user-visible requests failed.

The platform does not just apply the exclusion rules. For every rule it also
reports how many requests the rule removed and what the error rate would be
with that rule switched off, so a reviewer can disagree with a rule and see
the consequence.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.exclusions import ExclusionRule
from chabagan.core.model import RequestObservation


@dataclass(frozen=True)
class ExclusionEffect:
    """What one exclusion rule did to the indicator."""

    rule_id: str
    enabled: bool
    description: str  # the rule in words, for example "is_canary = true"
    matched: int  # requests the rule matches
    matched_errors: int  # how many of those failed
    error_rate_without: float | None  # user-visible error rate with this rule off; None if it is already off


@dataclass(frozen=True)
class Indicator:
    total_requests: int  # every request, before exclusions
    raw_errors: int
    user_visible_total: int  # after exclusions
    user_visible_errors: int
    exclusions: tuple[ExclusionEffect, ...]

    @property
    def raw_error_rate(self) -> float:
        """What a dashboard that applies no exclusions would show."""
        return _ratio(self.raw_errors, self.total_requests)

    @property
    def error_rate(self) -> float:
        return _ratio(self.user_visible_errors, self.user_visible_total)

    @property
    def success_ratio(self) -> float:
        """The service level indicator itself."""
        return 1 - self.error_rate


def user_visible(
    requests: Sequence[RequestObservation], rules: Sequence[ExclusionRule]
) -> list[RequestObservation]:
    """The requests left after every enabled exclusion rule is applied."""
    enabled = [rule for rule in rules if rule.enabled]
    return [request for request in requests if not any(rule.matches(request) for rule in enabled)]


def compute_indicator(requests: Sequence[RequestObservation], rules: Sequence[ExclusionRule]) -> Indicator:
    enabled_ids = {rule.id for rule in rules if rule.enabled}

    # Which rules match each request. Worked out once; every figure below reuses it.
    tagged = [(request, {rule.id for rule in rules if rule.matches(request)}) for request in requests]

    def kept_when(active_ids: set[str]) -> list[RequestObservation]:
        return [request for request, matched in tagged if not (matched & active_ids)]

    effects = []
    for rule in rules:
        matched = [request for request, rule_ids in tagged if rule.id in rule_ids]
        without_this_rule = kept_when(enabled_ids - {rule.id}) if rule.enabled else None
        effects.append(
            ExclusionEffect(
                rule_id=rule.id,
                enabled=rule.enabled,
                description=rule.describe(),
                matched=len(matched),
                matched_errors=_count_errors(matched),
                error_rate_without=(
                    _ratio(_count_errors(without_this_rule), len(without_this_rule))
                    if without_this_rule is not None
                    else None
                ),
            )
        )

    kept = kept_when(enabled_ids)
    return Indicator(
        total_requests=len(requests),
        raw_errors=_count_errors(requests),
        user_visible_total=len(kept),
        user_visible_errors=_count_errors(kept),
        exclusions=tuple(effects),
    )


def _count_errors(requests: Sequence[RequestObservation]) -> int:
    return sum(1 for request in requests if request.failed)


def _ratio(part: int, whole: int) -> float:
    return part / whole if whole else 0.0
