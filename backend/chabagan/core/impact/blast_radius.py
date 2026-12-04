"""The blast radius: what the failure reaches, kept as narrow as the evidence allows (statement R3).

The scope is the smallest unit that holds the failures: one pod, one canary
subset, one route, or the calls to one dependency. It is never widened to
services that only share a namespace, a team, or a dependency in the other
direction; those are listed as left out, with the reason.
"""
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Sequence

from chabagan.core.impact.dependencies import DependencyGraph
from chabagan.core.model import RequestObservation

POD = "pod"
SUBSET = "canary subset"
ROUTE = "route"
DEPENDENCY = "dependency"
SERVICE = "service"
CONFINED_SCOPES = (POD, SUBSET, ROUTE)  # a subset of the service, in the words of the severity table


@dataclass(frozen=True)
class RouteImpact:
    route: str
    failed: int
    total: int


@dataclass(frozen=True)
class BlastRadius:
    scope: str
    scope_name: str
    services: list[str]  # the failing service and the callers its failures reach, from the user entry point inward
    called_dependency: str | None  # the callee the failing calls go to; never counted as hit by them
    routes: list[RouteImpact]  # user-visible routes with failures
    user_visible_failures: int
    user_visible_requests: int
    user_visible_error_rate: float
    left_out: list[dict]  # services checked and not included, with the reason

    def record(self) -> dict:
        return asdict(self)


def blast_radius(
    lead: dict | None,
    service: str,
    entry: str,
    indicator: dict,
    visible_requests: Sequence[RequestObservation],
    graph: DependencyGraph,
    directory: Sequence[str],
) -> BlastRadius:
    """lead: the incident's lead finding record; service: the service the SLO covers; entry: where users reach it."""
    failing = (lead or {}).get("caller") or service
    upstream = (lead or {}).get("upstream")
    services = graph.path_to_users(failing, entry)
    routes = _routes(visible_requests)
    scope, scope_name = _scope(lead, failing, upstream, routes)
    return BlastRadius(
        scope=scope,
        scope_name=scope_name,
        services=services,
        called_dependency=upstream if upstream and upstream not in services else None,
        routes=routes,
        user_visible_failures=indicator["user_visible_errors"],
        user_visible_requests=indicator["user_visible_total"],
        user_visible_error_rate=indicator["error_rate"],
        left_out=_left_out(directory, services, upstream, failing, graph),
    )


def _scope(lead: dict | None, failing: str, upstream: str | None, routes: list[RouteImpact]) -> tuple[str, str]:
    lead = lead or {}
    if lead.get("pod"):
        return POD, lead["pod"]
    if lead.get("subset"):
        return SUBSET, f"{lead['subset']} of {upstream or failing}"
    if len(routes) == 1:
        return ROUTE, routes[0].route
    if upstream:
        return DEPENDENCY, f"{failing} calling {upstream}"
    return SERVICE, failing


def _routes(requests: Sequence[RequestObservation]) -> list[RouteImpact]:
    totals = Counter(request.route for request in requests)
    failed = Counter(request.route for request in requests if request.failed)
    return [RouteImpact(route, failed[route], totals[route]) for route in sorted(failed)]


def _left_out(directory: Sequence[str], services: list[str], upstream: str | None, failing: str, graph: DependencyGraph) -> list[dict]:
    reasons = []
    for name in directory:
        if name in services or name == upstream:
            continue
        if (failing, name) in graph.edges:
            reason = f"{failing} calls it, but a failure does not travel to a callee"
        else:
            reason = "no failing call reaches it from this failure"
        reasons.append({"service": name, "reason": reason})
    return reasons
