"""A circuit breaker for the model adapters (statement R16, Section 19).

After a few failures in a row the breaker opens: for a while no call is made
at all, each request fails at once, and the rules take over. After the pause
one call is tried again; a success closes the breaker. Each adapter has its
own breaker, so a model outage never blocks the other adapters.
"""
import time
from typing import Callable

from chabagan.core.agent.policy import AgentView, PolicyAnswer, PolicyUnavailable
from chabagan.core.attribution.reasoning import EvidencePacket, ReasoningResult, ReasoningUnavailable


class CircuitBreaker:
    def __init__(self, failures: int = 3, open_seconds: float = 60, clock: Callable[[], float] = time.monotonic):
        self.failures = failures
        self.open_seconds = open_seconds
        self._clock = clock
        self._count = 0
        self._open_until: float | None = None

    def refusal(self) -> str | None:
        """Why no call may be made now, or None when the breaker lets one through."""
        if self._open_until is not None and self._clock() < self._open_until:
            seconds = int(self._open_until - self._clock())
            return f"the model failed {self._count} times in a row; the breaker is open for {seconds} more seconds and the rules answer"
        return None

    def succeeded(self) -> None:
        self._count, self._open_until = 0, None

    def failed(self) -> None:
        self._count += 1
        if self._count >= self.failures:
            self._open_until = self._clock() + self.open_seconds


class BreakerReasoning:
    """The Attribute step's model behind a breaker. While it is open the rules read the evidence."""

    def __init__(self, inner, breaker: CircuitBreaker):
        self._inner = inner
        self._breaker = breaker

    def refusal(self) -> str | None:
        """Why the model is not called now, or None: the readiness check reports it (R17)."""
        return self._breaker.refusal()

    def propose_attribution(self, packet: EvidencePacket) -> ReasoningResult:
        why = self._breaker.refusal()
        if why:
            raise ReasoningUnavailable(why)
        try:
            result = self._inner.propose_attribution(packet)
        except ReasoningUnavailable:
            self._breaker.failed()
            raise
        self._breaker.succeeded()
        return result


class BreakerPolicy:
    """The agent's model behind a breaker. While it is open the run stops and waits for a person."""

    def __init__(self, inner, breaker: CircuitBreaker):
        self._inner = inner
        self._breaker = breaker
        self.name = inner.name

    def next_step(self, view: AgentView, tools: list[dict]) -> PolicyAnswer:
        why = self._breaker.refusal()
        if why:
            raise PolicyUnavailable(why)
        try:
            answer = self._inner.next_step(view, tools)
        except PolicyUnavailable:
            self._breaker.failed()
            raise
        self._breaker.succeeded()
        return answer
