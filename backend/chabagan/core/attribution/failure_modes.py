"""The failure modes an error response can stand for, and how each one shows itself.

A 503 on a caller means "this call was rejected", not "the callee is down"
(statement Decision 2). Each mode lists the proxy's response flag, phrases
from proxy log messages, the counters that move, and the configuration
fields that can produce it. The readings follow the Section 17 corrections
(items 2, 7 and 8): the pending-overflow counter is the one that counts the
503s, and a deadline is a 504.
"""
from dataclasses import dataclass

ABOVE_ZERO = "above_zero"  # the counter is a failure signal when it is above zero
AT_ZERO = "at_zero"  # the gauge is a failure signal when it reads zero
CONTEXT_ONLY = "context_only"  # never a signal alone; shown beside the mode's other evidence

LOWER = "lower"
HIGHER = "higher"


@dataclass(frozen=True)
class Counter:
    suffix: str  # the end of the metric name, so 'envoy_cluster_' and other prefixes do not matter
    shows: str
    fires: str = ABOVE_ZERO
    counts_requests: bool = False  # its value can be compared with the number of failed requests
    distinguishing: bool = False  # the counter that separates this mode from the others


@dataclass(frozen=True)
class FailureMode:
    id: str
    title: str
    explanation: str
    response_flags: tuple[str, ...] = ()
    status_codes: tuple[int, ...] = ()
    log_phrases: tuple[str, ...] = ()  # lower case
    counters: tuple[Counter, ...] = ()
    config_fields: tuple[str, ...] = ()  # fragments of a field path that can produce this mode
    worse_when: str | None = None  # the direction of a numeric change that produces it
    cause_needs: tuple[str, ...] = ()  # what evidence would let a cause be named


POOL_OVERFLOW = FailureMode(
    id="pool_overflow",
    title="Connection pool overflow",
    explanation=(
        "The caller's own sidecar rejected the call because a connection-pool limit was reached. "
        "The upstream did not fail: a configured limit turned the requests away."
    ),
    response_flags=("UO",),
    log_phrases=("overflow",),
    counters=(
        Counter(
            "upstream_rq_pending_overflow",
            "counts the requests rejected because the pending queue was full",
            counts_requests=True,
            distinguishing=True,
        ),
        Counter("upstream_cx_overflow", "fires first, when the connection limit is reached and requests start to queue (the leading indicator)"),
        Counter("circuit_breakers_default_cx_open", "the connection circuit breaker is open"),
    ),
    config_fields=("connectionPool",),
    worse_when=LOWER,
    cause_needs=("a revision of the connection-pool limits on the upstream's DestinationRule",),
)

NO_HEALTHY_UPSTREAM = FailureMode(
    id="no_healthy_upstream",
    title="No healthy upstream",
    explanation="The caller found no healthy host to send the call to: the upstream's hosts are ejected or down.",
    response_flags=("UH",),
    log_phrases=("no healthy upstream",),
    counters=(
        Counter("outlier_detection_ejections_active", "hosts the caller has ejected from its pool", distinguishing=True),
    ),
    config_fields=("outlierDetection",),
    cause_needs=("an error log from the upstream service", "a change to the upstream or to its outlier detection"),
)

DEADLINE_EXCEEDED = FailureMode(
    id="deadline_exceeded",
    title="Deadline exceeded",
    explanation="The upstream did not answer within the request deadline. The proxy answers 504 for this, not 503.",
    response_flags=("UT",),
    status_codes=(504,),
    log_phrases=("request timeout",),
    counters=(Counter("upstream_rq_timeout", "counts the requests that hit the deadline", counts_requests=True, distinguishing=True),),
    config_fields=("timeout",),
    worse_when=LOWER,
    cause_needs=("latency figures for the upstream", "a change to the route's timeout"),
)

UPSTREAM_ERROR = FailureMode(
    id="upstream_error",
    title="Upstream answered with an error",
    explanation="The call reached the upstream and the upstream itself answered with an error: its own SERVER span carries it.",
    log_phrases=("upstream returned 5",),
    config_fields=("version", "image", "subsets"),
    cause_needs=("an error log from the upstream service", "a deployment, image or configuration change on the upstream"),
)

RATE_LIMITED = FailureMode(
    id="rate_limited",
    title="Rate limited by the mesh",
    explanation="The mesh's local rate limiter turned the request away with a 429 before it reached the application.",
    response_flags=("RL",),
    status_codes=(429,),
    log_phrases=("rate_limited", "rate limited"),
    counters=(
        Counter("local_rate_limited", "counts the requests the local rate limiter turned away", counts_requests=True, distinguishing=True),
        Counter("local_rate_limit_enforced", "counts the requests on which the limit was enforced", counts_requests=True),
    ),
    config_fields=("token_bucket", "ratelimit"),
    worse_when=LOWER,
    cause_needs=("a revision of the rate limiter's token bucket",),
)

RETRY_EXHAUSTED = FailureMode(
    id="retry_exhausted",
    title="Retries exhausted",
    explanation=(
        "The mesh retried the failing call until its retry limit ran out. "
        "Retries multiply the failed attempts the upstream receives; they are not more users failing."
    ),
    response_flags=("URX",),
    log_phrases=("retry exhausted", "retry limit"),
    counters=(
        Counter("upstream_rq_retry", "counts the attempts after the first", counts_requests=True, distinguishing=True),
        Counter("upstream_rq_retry_limit_exceeded", "counts the requests that failed after using every retry"),
        Counter("upstream_rq_total", "counts every attempt sent upstream, retries included", fires=CONTEXT_ONLY),
        Counter("upstream_rq_retry_success", "counts the retries that succeeded", fires=CONTEXT_ONLY),
    ),
    config_fields=("retries",),
    worse_when=HIGHER,
    cause_needs=("a revision of the route's retry policy",),
)

CONNECTION_TERMINATED = FailureMode(
    id="connection_terminated",
    title="Upstream connection terminated",
    explanation=(
        "The connection to one host was cut while a request was in flight. "
        "This is how a crashing or restarting pod looks from the proxy."
    ),
    response_flags=("UC",),
    log_phrases=("crashloopbackoff", "back-off restarting"),
    counters=(
        Counter("kube_pod_container_status_restarts_total", "counts the container restarts of the pod", distinguishing=True),
        Counter("kube_pod_status_ready", "the pod is not ready", fires=AT_ZERO),
    ),
    cause_needs=("the container's exit reason or crash log", "a deployment or image change for the pod"),
)

FAILURE_MODES = (
    POOL_OVERFLOW,
    NO_HEALTHY_UPSTREAM,
    DEADLINE_EXCEEDED,
    UPSTREAM_ERROR,
    RATE_LIMITED,
    RETRY_EXHAUSTED,
    CONNECTION_TERMINATED,
)


def mode_for_flag(flag: object) -> FailureMode | None:
    """The mode a proxy response flag names. '-' means the proxy set no flag."""
    return next((mode for mode in FAILURE_MODES if flag in mode.response_flags), None)


def mode_for_status(status: object) -> FailureMode | None:
    """The mode a status code names by itself. A 503 names none: it needs a flag or a span to be read."""
    try:
        code = int(status)
    except (TypeError, ValueError):
        return None
    return next((mode for mode in FAILURE_MODES if code in mode.status_codes), None)


def mode_for_text(text: str) -> FailureMode | None:
    """The mode a log message describes, for logs that carry no response flag."""
    lowered = text.lower()
    return next((mode for mode in FAILURE_MODES if any(phrase in lowered for phrase in mode.log_phrases)), None)


def counter_for(metric_name: str) -> tuple[FailureMode, Counter] | None:
    for mode in FAILURE_MODES:
        for counter in mode.counters:
            if metric_name.endswith(counter.suffix):
                return mode, counter
    return None
