"""Which service calls which, read from the traces (statement R3, "the dependency graph between services").

An edge runs from the caller to the callee. It comes from a CLIENT span that
names its server, or from a span whose parent belongs to another service.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.model import TraceSpan

SERVER_ATTRIBUTES = ("server.address", "peer.service")


@dataclass(frozen=True)
class DependencyGraph:
    edges: frozenset[tuple[str, str]]  # (caller, callee)

    def callers_of(self, service: str) -> list[str]:
        return sorted(caller for caller, callee in self.edges if callee == service)

    def path_to_users(self, service: str, entry: str) -> list[str]:
        """The services a failure at `service` travels through to reach users, from the entry point inward.

        Only callers are followed. A service that `service` calls, or that
        merely sits next to it, is never added.
        """
        seen, frontier = [service], [service]
        while frontier:
            current = frontier.pop()
            for caller in self.callers_of(current):
                if caller not in seen:
                    seen.append(caller)
                    frontier.append(caller)
        if entry not in seen:
            seen.append(entry)
        return [entry, *[name for name in reversed(seen) if name != entry]]


def dependency_graph(spans: Sequence[TraceSpan], entry_edges: Sequence[tuple[str, str]] = ()) -> DependencyGraph:
    """entry_edges: calls known from the configuration, such as the edge that measures a service."""
    by_id = {(span.trace_id, span.span_id): span for span in spans}
    edges = set(entry_edges)
    for span in spans:
        server = _named_server(span)
        if span.span_kind == "CLIENT" and server and server != span.service:
            edges.add((span.service, server))
        parent = by_id.get((span.trace_id, span.parent_span_id))
        if parent is not None and parent.service != span.service:
            edges.add((parent.service, span.service))
    return DependencyGraph(frozenset(edges))


def _named_server(span: TraceSpan) -> str | None:
    for name in SERVER_ATTRIBUTES:
        value = span.attributes.get(name)
        if value:
            return str(value)
    return None
