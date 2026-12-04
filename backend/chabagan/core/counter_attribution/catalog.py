"""How Envoy reports each failure, and which counter proves which configuration field caused it.

A 503 looks the same to a user. The response flag and the reporter say why:
UO is a limit refusing the call before it leaves (at the caller or at a
waypoint), UH is no healthy host left, "-" at both reporters is the upstream
itself answering 503. Each limit has its own counter, so the counter that
rises names the field.
"""
from dataclasses import dataclass

OVERFLOW = "overflow"  # UO: a connection-pool limit refused the call
NO_HEALTHY = "no_healthy_upstream"  # UH: every host was ejected
PARTIAL_EJECTION = "partial_ejection"  # some hosts ejected: no 503s, the rest work harder
UPSTREAM_ERROR = "upstream_error"  # the upstream answered 503 itself (seen at both reporters)
RATE_LIMITED = "rate_limited"  # RL or 429
SLOW = "slow_upstream"  # latency only: the upstream answers, slowly

MODE_TITLES = {
    OVERFLOW: "Connection pool overflow",
    NO_HEALTHY: "No healthy upstream (all hosts ejected)",
    PARTIAL_EJECTION: "Partial outlier ejection",
    UPSTREAM_ERROR: "The upstream answered with errors",
    RATE_LIMITED: "Rate limited by the mesh",
    SLOW: "Slow upstream",
}

LOWER, HIGHER = "lower", "higher"  # the direction of a numeric change that makes the failure more likely


@dataclass(frozen=True)
class Mechanism:
    counter: str  # the Envoy counter that rises when this field binds
    field: str  # the end of the configuration field's path
    harmful: str  # LOWER or HIGHER
    mode: str


MECHANISMS = (
    Mechanism("envoy_cluster_upstream_cx_overflow", "connectionPool.tcp.maxConnections", LOWER, OVERFLOW),
    Mechanism("envoy_cluster_upstream_rq_pending_overflow", "connectionPool.http.http1MaxPendingRequests", LOWER, OVERFLOW),
    Mechanism("envoy_cluster_upstream_rq_active_overflow", "connectionPool.http.http2MaxRequests", LOWER, OVERFLOW),
    Mechanism("envoy_cluster_outlier_detection_ejections_active", "outlierDetection.consecutive5xxErrors", LOWER, NO_HEALTHY),
    Mechanism("envoy_cluster_outlier_detection_ejections_active", "outlierDetection.maxEjectionPercent", HIGHER, NO_HEALTHY),
)
EJECTIONS = "envoy_cluster_outlier_detection_ejections_active"
# Changes that alter how the upstream application itself behaves: they can produce errors the upstream reports.
APPLICATION_SOURCES = ("feature_flag", "k8s_audit", "gitops")


def mode_of(flag: str, code: str) -> str:
    if flag == "UO":
        return OVERFLOW
    if flag == "UH":
        return NO_HEALTHY
    if flag == "RL" or code == "429":
        return RATE_LIMITED
    return UPSTREAM_ERROR  # no proxy flag: the upstream answered with the error itself


def mechanisms_for(mode: str) -> list[Mechanism]:
    wanted = NO_HEALTHY if mode in (NO_HEALTHY, PARTIAL_EJECTION) else mode
    return [item for item in MECHANISMS if item.mode == wanted]
