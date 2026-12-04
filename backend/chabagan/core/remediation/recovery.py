"""Was the incident's failure removed, and did the indicator recover? (statement R5, R6)

A successful action is not a recovery. After an action, the next window of
telemetry is measured with the same R1 calculation, and only that decides.
"""
from dataclasses import asdict, dataclass

from chabagan.core.attribution.finding import USER_VISIBLE
from chabagan.core.incidents.incident import Incident
from chabagan.core.observe import ServiceObservation
from chabagan.core.planning.ladder import subset_weight_field
from chabagan.core.ports import Remediation


@dataclass(frozen=True)
class Verification:
    number: int
    dataset_id: str  # the window that was measured
    recovered: bool
    cause_removed: bool
    healed: str | None  # which failing population the action removed
    user_visible_errors: int
    user_visible_total: int
    error_rate: float
    burn_rate: float
    threshold: float
    simulated: bool = True  # the window comes from the simulated cluster, not a live one

    def record(self) -> dict:
        return asdict(self)


def cause_removed(incident: Incident, cluster: Remediation) -> bool:
    """No field still holds the value the cause set: rolled back, or set to an edited value a person chose."""
    cause = incident.cause
    if cause is None:
        return False
    live = [cluster.current_value(incident.dataset_id, cause["object"], field["field"]) for field in cause["fields"]]
    return all(value is not None and value != field["current_value"] for value, field in zip(live, cause["fields"]))


def canary_drained(incident: Incident, cluster: Remediation) -> bool:
    """The failing canary subset no longer receives traffic."""
    lead = incident.lead_finding or {}
    route, subset = lead.get("canary_route"), lead.get("subset")
    if not route or not subset:
        return False
    return cluster.current_value(incident.dataset_id, route, subset_weight_field(subset)) == "0"


def healed_population(incident: Incident, cluster: Remediation) -> tuple[str | None, bool]:
    """Which failing requests the actions so far have removed, and whether the cause itself is gone."""
    removed = cause_removed(incident, cluster)
    population = (incident.lead_finding or {}).get("population") or USER_VISIBLE
    if removed:
        return population, True
    if canary_drained(incident, cluster):
        return population, False
    return None, False


def measure(number: int, dataset_id: str, observation: ServiceObservation, healed: str | None, removed: bool, threshold: float) -> Verification:
    indicator = observation.indicator
    return Verification(
        number=number,
        dataset_id=dataset_id,
        recovered=observation.burn_rate <= threshold,
        cause_removed=removed,
        healed=healed,
        user_visible_errors=indicator.user_visible_errors,
        user_visible_total=indicator.user_visible_total,
        error_rate=indicator.error_rate,
        burn_rate=observation.burn_rate,
        threshold=threshold,
    )


def budget_used(incident: Incident) -> dict:
    """The error budget this incident used: its failed user-visible requests, during the incident and after each fix."""
    budget = (incident.indicator or {}).get("budget") or {}
    total = round(budget.get("budget_requests") or 0)  # whole requests; the stored figure may carry float noise
    failed = (incident.indicator or {}).get("user_visible_errors", 0) + sum(
        item["user_visible_errors"] for item in incident.verifications
    )
    return {
        "failed_requests": failed,
        "budget_requests": total,
        "consumed_fraction": failed / total if total else 0.0,
    }
